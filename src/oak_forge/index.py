"""Project-level SQLite index for cross-campaign subtask, recipe-diff, note, and Pareto leaderboard retrieval.

The index is a derived, rebuildable view stored under PROJECT/.oak-forge/index.sqlite. Campaign
directories remain the source of truth: every campaign the project creates is listed in
PROJECT/.oak-forge/campaigns.json, and every query first re-indexes the listed campaigns, so a deleted
or stale index rebuilds itself. Each row carries what the records it was built from are worth:
`integrity` (records.check_candidate: do they match the framework's receipts, ledger and archived
outcome) and, on the leaderboard, `inputs` (are the campaign's pinned inputs still the current files).
A contradicted row is never ranked or Pareto-optimal; a row measured on inputs that changed is ranked
after every current row. In the V0.4 study an edited record reached rank 1 and the old campaign's rows
outranked its rebased successor with nothing to tell them apart.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import time

from . import records
from .runtime.kernel import atomic_json, digest

VERSION = 2  # PRAGMA user_version; an older derived index is dropped and rebuilt


SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    campaign_path TEXT PRIMARY KEY,
    campaign_sha256 TEXT,
    project_root TEXT,
    kind TEXT,
    scope TEXT,
    backend TEXT,
    goal TEXT,
    objective_metric TEXT,
    objective_direction TEXT,
    status TEXT,
    accepted INTEGER,
    accepted_candidate TEXT,
    inputs_sha256 TEXT,
    pins TEXT,
    rebased_from TEXT,
    updated_at REAL
);
CREATE TABLE IF NOT EXISTS subtasks (
    campaign_path TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    entry_kind TEXT NOT NULL,
    status TEXT NOT NULL,
    technique TEXT,
    hypothesis TEXT,
    rationale TEXT,
    parent TEXT,
    parameters TEXT,
    param_diff TEXT,
    category TEXT,
    failed_gates TEXT,
    metrics TEXT,
    accepted INTEGER NOT NULL DEFAULT 0,
    submitted_entry TEXT,
    rounds INTEGER NOT NULL DEFAULT 0,
    integrity TEXT,
    updated_at REAL,
    PRIMARY KEY (campaign_path, candidate_id)
);
CREATE TABLE IF NOT EXISTS notes (
    campaign_path TEXT NOT NULL,
    note_n INTEGER NOT NULL,
    kind TEXT NOT NULL,
    candidate_id TEXT,
    is_open INTEGER NOT NULL,
    actor TEXT,
    text TEXT NOT NULL,
    created_at REAL,
    PRIMARY KEY (campaign_path, note_n)
);
CREATE INDEX IF NOT EXISTS idx_subtasks_status ON subtasks(status);
CREATE INDEX IF NOT EXISTS idx_subtasks_category ON subtasks(category);
CREATE INDEX IF NOT EXISTS idx_subtasks_technique ON subtasks(technique);
CREATE INDEX IF NOT EXISTS idx_notes_kind_open ON notes(kind, is_open);
CREATE TABLE IF NOT EXISTS pin_state (
    path TEXT PRIMARY KEY,
    signature TEXT NOT NULL,
    sha256 TEXT
);
"""


def index_path(project_root: str | Path) -> Path:
    return Path(project_root).expanduser().resolve() / ".oak-forge" / "index.sqlite"


@contextmanager
def _connect(project_root: str | Path):
    path = index_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] < VERSION:
            # Derived data only: an index written by an older version is rebuilt from the campaigns.
            conn.executescript("DROP TABLE IF EXISTS campaigns; DROP TABLE IF EXISTS subtasks; "
                               "DROP TABLE IF EXISTS notes; DROP TABLE IF EXISTS pin_state;")
            conn.execute("PRAGMA user_version = %d" % VERSION)
        conn.executescript(SCHEMA)
        with conn:
            yield conn
    finally:
        conn.close()


def _project_root_for(campaign) -> Path | None:
    root = (campaign.frozen or {}).get("project_root")
    if root and Path(root).is_dir():
        return Path(root).resolve()
    return None


def registry_path(project_root: str | Path) -> Path:
    return Path(project_root).expanduser().resolve() / ".oak-forge" / "campaigns.json"


def register(project_root: str | Path, campaign_path: str | Path) -> None:
    """List a campaign in the project's registry (idempotent), so the index can always be rebuilt."""
    path = registry_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = str(Path(campaign_path).resolve())
    with path.with_suffix(".lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        known = registered(project_root)
        if entry not in known:
            atomic_json(path, {"schema_version": 1, "campaigns": known + [entry]})


def registered(project_root: str | Path) -> list[str]:
    try:
        value = json.loads(registry_path(project_root).read_text())
        return [item for item in value.get("campaigns", []) if isinstance(item, str)]
    except (OSError, ValueError, AttributeError):
        return []


def refresh(project_root: str | Path, extra=()) -> dict:
    """Re-index every campaign the project knows: its registry, campaigns named here, and campaigns an
    earlier index recorded (a V0.4 project has no registry yet). Returns what was indexed and what is gone."""
    from .campaign import Campaign  # campaign imports this module
    proj = Path(project_root).expanduser().resolve()
    known = registered(proj) + [str(Path(item).expanduser().resolve()) for item in extra]
    if index_path(proj).is_file():
        with _connect(proj) as conn:
            known += [row[0] for row in conn.execute("SELECT campaign_path FROM campaigns")]
    indexed, missing = [], []
    for path in dict.fromkeys(known):
        if not (Path(path) / "campaign.json").is_file():
            missing.append(path)
            continue
        campaign = Campaign(path)
        register(proj, campaign.root)
        index_campaign(campaign, project_root=proj)
        indexed.append(path)
    if missing:
        with _connect(proj) as conn:
            for path in missing:
                for table in ("campaigns", "subtasks", "notes"):
                    conn.execute("DELETE FROM %s WHERE campaign_path = ?" % table, (path,))
    return {"indexed": len(indexed), **({"missing_campaigns": missing} if missing else {})}


def _pin_signature(path: str) -> str | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return "%d:%d:%d:%d" % (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _inputs(conn, campaign_path: str, pins_json: str | None) -> dict:
    """Are a campaign's pinned inputs still the files on disk? A file whose stat signature is unchanged
    since it was last hashed is not hashed again."""
    pins = json.loads(pins_json or "[]")
    changed = []
    for pin in pins:
        signature = _pin_signature(pin["path"])
        if signature is None:
            changed.append(pin["path"])
            continue
        row = conn.execute("SELECT signature, sha256 FROM pin_state WHERE path = ?", (pin["path"],)).fetchone()
        if row and row["signature"] == signature:
            actual = row["sha256"]
        else:
            try:
                actual = digest(pin["path"])
            except OSError:
                actual = None
            conn.execute("INSERT OR REPLACE INTO pin_state (path, signature, sha256) VALUES (?, ?, ?)",
                         (pin["path"], signature, actual))
        if actual != pin["sha256"]:
            changed.append(pin["path"])
    successor = Path(campaign_path) / "successor.json"
    value = {"current": not changed}
    if changed:
        value["changed"] = sorted(set(changed))[:3]
        value["changed_count"] = len(set(changed))
    if successor.is_file():
        try:
            value["successor"] = json.loads(successor.read_text()).get("campaign")
        except (OSError, ValueError):
            value["successor"] = None
    return value


def index_campaign(campaign, project_root: str | Path | None = None) -> dict:
    """Upsert a campaign's state, candidates, submissions, explorations, recipe diffs, and notes."""
    proj = Path(project_root).expanduser().resolve() if project_root else _project_root_for(campaign)
    if proj is None:
        return {"indexed": False, "reason": "project_root_unavailable"}
    task = campaign.frozen["task"]
    obj = task.get("objective") or {}
    state = campaign.snapshot()
    dig = campaign.digest()
    notes = campaign.notes()
    camp_path = str(campaign.root.resolve())
    now = time.time()
    pins = sorted({(pin["path"], pin["sha256"]) for pin in campaign.frozen.get("pins", [])})
    pins_json = json.dumps([{"path": path, "sha256": sha} for path, sha in pins])
    task_sha = digest(campaign.root / "task.json")
    registry_file = registry_path(proj)
    if not registry_file.is_file() or camp_path not in registered(proj):
        register(proj, camp_path)

    with _connect(proj) as conn:
        conn.execute(
            """INSERT OR REPLACE INTO campaigns
               (campaign_path, campaign_sha256, project_root, kind, scope, backend, goal,
                objective_metric, objective_direction, status, accepted, accepted_candidate,
                inputs_sha256, pins, rebased_from, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (camp_path, campaign.identity, str(proj), task.get("kind"), task.get("scope"),
             (task.get("target") or {}).get("backend"), task.get("goal"),
             obj.get("metric"), obj.get("direction"), state.get("status"),
             1 if state.get("accepted") else 0, state.get("accepted_candidate"),
             hashlib.sha256(pins_json.encode()).hexdigest(), pins_json,
             (campaign.frozen.get("rebased_from") or {}).get("campaign")
             if isinstance(campaign.frozen.get("rebased_from"), dict) else campaign.frozen.get("rebased_from"), now),
        )
        conn.execute("DELETE FROM subtasks WHERE campaign_path = ?", (camp_path,))
        for cand in dig.get("candidates", []):
            rounds = cand.get("rounds", [])
            last = rounds[-1] if rounds else {}
            failed_gates, metrics = [], {}
            last_cat = cand.get("category")
            for phase, view in (last.get("gates") or {}).items():
                for g in view.get("failed_gates", []):
                    if g not in failed_gates:
                        failed_gates.append(g)
                for k, v in (view.get("values") or {}).items():
                    metrics[f"{phase}.{k}"] = v
                    metrics.setdefault(k, v)
                for k, pinfo in (view.get("paired") or {}).items():
                    if isinstance(pinfo, dict) and "value" in pinfo:
                        metrics[f"{phase}.{k}.point"] = pinfo["value"]
                if not last_cat and view.get("passed") is False:
                    last_cat = view.get("category")
            entry_kind = "submission" if cand.get("submitted") else "candidate"
            checked = records.check_candidate(campaign.root, cand["candidate_id"], task=task, task_sha=task_sha)
            integrity = {"ok": checked["ok"], **({"reason": checked["reason"]} if "reason" in checked else {})}
            conn.execute(
                """INSERT OR REPLACE INTO subtasks
                   (campaign_path, candidate_id, entry_kind, status, technique, hypothesis, rationale,
                    parent, parameters, param_diff, category, failed_gates, metrics, accepted,
                    submitted_entry, rounds, integrity, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (camp_path, cand["candidate_id"], entry_kind, cand.get("status", "unknown"),
                 cand.get("technique"), cand.get("hypothesis"), cand.get("rationale"),
                 cand.get("parent"), json.dumps(cand.get("parameters") or {}, ensure_ascii=False),
                 json.dumps(cand.get("param_diff") or {}, ensure_ascii=False),
                 last_cat, json.dumps(failed_gates, ensure_ascii=False),
                 json.dumps(metrics, ensure_ascii=False), 1 if cand.get("status") == "accepted" else 0,
                 cand.get("submitted"), len(rounds), json.dumps(integrity), now),
            )
        for prop in dig.get("not_run", []):
            entry_kind = "submission" if prop.get("submitted") else "candidate"
            status = "held:" + prop["held"] if prop.get("held") else "not_run"
            conn.execute(
                """INSERT OR REPLACE INTO subtasks
                   (campaign_path, candidate_id, entry_kind, status, technique, hypothesis, rationale,
                    parent, parameters, param_diff, category, failed_gates, metrics, accepted,
                    submitted_entry, rounds, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (camp_path, prop["id"], entry_kind, status, prop.get("technique"), prop.get("hypothesis"),
                 prop.get("rationale"), prop.get("parent"), "{}", "{}", None, "[]", "{}", 0,
                 prop.get("submitted"), 0, now),
            )
        for exp in dig.get("explorations", []):
            exp_id = "explore:" + str(exp.get("exploration") or exp.get("id", "unknown"))
            conn.execute(
                """INSERT OR REPLACE INTO subtasks
                   (campaign_path, candidate_id, entry_kind, status, technique, hypothesis, rationale,
                    parent, parameters, param_diff, category, failed_gates, metrics, accepted,
                    submitted_entry, rounds, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (camp_path, exp_id, "exploration", exp.get("status", "unknown"), exp.get("technique"),
                 exp.get("hypothesis"), None, None, "{}", "{}", exp.get("category"),
                 json.dumps(exp.get("failing") or [], ensure_ascii=False), "{}", 0, None, 1, now),
            )
        conn.execute("DELETE FROM notes WHERE campaign_path = ?", (camp_path,))
        for note in notes:
            conn.execute(
                """INSERT OR REPLACE INTO notes
                   (campaign_path, note_n, kind, candidate_id, is_open, actor, text, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (camp_path, note["n"], note["kind"], note.get("candidate"),
                 1 if note.get("open") else 0, note.get("actor"), note["text"], note.get("at")),
            )
    return {"indexed": True, "campaign": camp_path, "index": str(index_path(proj))}


def _row_to_subtask(r) -> dict:
    pdiff = json.loads(r["param_diff"] or "{}")
    return {
        "campaign": r["campaign_path"], "task_kind": r["task_kind"], "backend": r["backend"],
        "campaign_status": r["campaign_status"], "candidate_id": r["candidate_id"],
        "entry_kind": r["entry_kind"], "status": r["status"], "accepted": bool(r["accepted"]),
        "technique": r["technique"], "hypothesis": r["hypothesis"], "rationale": r["rationale"],
        "parent": r["parent"], "parameters": json.loads(r["parameters"] or "{}"),
        **({"param_diff": pdiff} if pdiff else {}),
        "category": r["category"],
        "failed_gates": json.loads(r["failed_gates"] or "[]"),
        "metrics": json.loads(r["metrics"] or "{}"),
        "submitted_entry": r["submitted_entry"], "rounds": r["rounds"],
        **({"integrity": json.loads(r["integrity"])} if r["integrity"] else {}),
    }


def query_subtasks(project_root: str | Path, *, entry_kind: str | None = None, status: str | None = None,
                   failure: str | None = None, technique: str | None = None, accepted: bool | None = None,
                   text: str | None = None, campaign: str | None = None, limit: int = 50) -> list[dict]:
    """Query indexed subtasks across all campaigns of a project."""
    clauses, params = [], []
    if entry_kind:
        clauses.append("s.entry_kind = ?")
        params.append(entry_kind)
    if status:
        clauses.append("s.status = ?")
        params.append(status)
    if failure:
        clauses.append("s.category = ?")
        params.append(failure)
    if technique:
        clauses.append("s.technique = ?")
        params.append(technique)
    if accepted is not None:
        clauses.append("s.accepted = ?")
        params.append(1 if accepted else 0)
    if campaign:
        clauses.append("s.campaign_path = ?")
        params.append(str(Path(campaign).expanduser().resolve()))
    if text:
        like = f"%{text}%"
        clauses.append("(s.candidate_id LIKE ? OR s.hypothesis LIKE ? OR COALESCE(s.rationale, '') LIKE ? "
                       "OR COALESCE(s.technique, '') LIKE ? OR COALESCE(s.failed_gates, '') LIKE ? "
                       "OR COALESCE(s.param_diff, '') LIKE ?)")
        params.extend([like] * 6)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (f"SELECT s.*, c.kind AS task_kind, c.backend, c.status AS campaign_status "
           f"FROM subtasks s LEFT JOIN campaigns c ON s.campaign_path = c.campaign_path "
           f"{where} ORDER BY s.accepted DESC, s.updated_at DESC LIMIT ?")
    params.append(max(1, min(int(limit), 500)))
    with _connect(project_root) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_subtask(r) for r in rows]


def _dominates(m_a: dict, m_b: dict, axes: list[tuple[str, str]]) -> bool:
    """Does candidate A Pareto-dominate candidate B on all specified (metric, direction) axes?"""
    strictly_better = False
    for name, direction in axes:
        va, vb = m_a.get(name), m_b.get(name)
        if type(va) not in (int, float) or type(vb) not in (int, float) or not (math.isfinite(va) and math.isfinite(vb)):
            return False
        if direction == "min":
            if va > vb:
                return False
            if va < vb:
                strictly_better = True
        else:
            if va < vb:
                return False
            if va > vb:
                strictly_better = True
    return strictly_better


def query_leaderboard(project_root: str | Path, *, metric: str | None = None, direction: str | None = None,
                      pareto: list[tuple[str, str]] | None = None, campaign: str | None = None,
                      limit: int = 50, include_stale: bool = False) -> list[dict]:
    """Mechanical leaderboard with multi-metric Pareto frontier marking.

    Only rows whose records check out (integrity ok) and whose campaign's pinned inputs are still the
    current files are ranked against each other and can be Pareto-optimal. Rows measured on inputs that
    have since changed follow them, marked `inputs.current: false` (with `include_stale` they compete
    too). Rows whose records contradict the framework's receipts get `rank: null` and come last."""
    clauses = ["s.rounds > 0", "s.entry_kind != 'exploration'"]
    params = []
    if campaign:
        clauses.append("s.campaign_path = ?")
        params.append(str(Path(campaign).expanduser().resolve()))
    sql = (f"SELECT s.*, c.kind AS task_kind, c.backend, c.status AS campaign_status, "
           f"c.objective_metric, c.objective_direction, c.pins AS campaign_pins "
           f"FROM subtasks s LEFT JOIN campaigns c ON s.campaign_path = c.campaign_path "
           f"WHERE {' AND '.join(clauses)}")
    with _connect(project_root) as conn:
        rows = conn.execute(sql, params).fetchall()
        inputs = {path: _inputs(conn, path, pins) for path, pins in
                  {r["campaign_path"]: r["campaign_pins"] for r in rows}.items()}
    if not rows:
        return []
    primary_metric = metric or next((r["objective_metric"] for r in rows if r["objective_metric"]), None)
    primary_dir = direction or next((r["objective_direction"] for r in rows if r["objective_direction"]), "min")
    if primary_dir not in ("min", "max"):
        raise ValueError("leaderboard direction must be min or max")

    items = [_row_to_subtask(r) for r in rows]
    for it in items:
        it["inputs"] = inputs[it["campaign"]]
    axes = list(pareto) if pareto else ([(primary_metric, primary_dir)] if primary_metric else [])
    for _, d in axes:
        if d not in ("min", "max"):
            raise ValueError("pareto axis direction must be min or max")

    trusted = lambda it: (it.get("integrity") or {}).get("ok") is not False
    current = lambda it: include_stale or it["inputs"]["current"]
    # Pareto optimality among trusted, current, clean candidates; if none are clean, among trusted current ones
    eligible_pool = ([it for it in items if trusted(it) and current(it) and it["category"] is None]
                     or [it for it in items if trusted(it) and current(it)])
    for it in items:
        if not axes or it not in eligible_pool or any(type(it["metrics"].get(m)) not in (int, float) for m, _ in axes):
            it["pareto_optimal"] = False
        else:
            it["pareto_optimal"] = not any(_dominates(other["metrics"], it["metrics"], axes)
                                           for other in eligible_pool if other is not it)

    def sort_key(it):
        val = it["metrics"].get(primary_metric) if primary_metric else None
        has_val = type(val) in (int, float) and math.isfinite(val)
        score = (val if primary_dir == "min" else -val) if has_val else math.inf
        return (not trusted(it), not current(it), not it["accepted"], it["category"] is not None,
                not it["pareto_optimal"], score)

    ranked = sorted(items, key=sort_key)[:max(1, min(int(limit), 500))]
    position = 0
    for it in ranked:
        if trusted(it):
            position += 1
            it["rank"] = position
        else:
            it["rank"] = None
            it["excluded"] = "its records contradict the framework's receipts: " + it["integrity"].get("reason", "")
    return ranked


def query_notes(project_root: str | Path, *, kind: str | None = None, open_only: bool = False,
                text: str | None = None, campaign: str | None = None, limit: int = 50) -> list[dict]:
    """Query indexed campaign notes across all campaigns of a project."""
    clauses, params = [], []
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    if open_only:
        clauses.append("is_open = 1")
    if campaign:
        clauses.append("campaign_path = ?")
        params.append(str(Path(campaign).expanduser().resolve()))
    if text:
        clauses.append("text LIKE ?")
        params.append(f"%{text}%")
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"SELECT * FROM notes {where} ORDER BY created_at DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    with _connect(project_root) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [{
        "campaign": r["campaign_path"], "n": r["note_n"], "kind": r["kind"],
        "candidate": r["candidate_id"], "open": bool(r["is_open"]),
        "actor": r["actor"], "text": r["text"], "at": r["created_at"],
    } for r in rows]


def query_campaigns(project_root: str | Path, *, status: str | None = None,
                    accepted: bool | None = None, limit: int = 50) -> list[dict]:
    """List indexed campaigns of a project."""
    clauses, params = [], []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if accepted is not None:
        clauses.append("accepted = ?")
        params.append(1 if accepted else 0)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"SELECT * FROM campaigns {where} ORDER BY updated_at DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    with _connect(project_root) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [{
        "campaign": r["campaign_path"], "campaign_sha256": r["campaign_sha256"],
        "kind": r["kind"], "scope": r["scope"], "backend": r["backend"], "goal": r["goal"],
        "status": r["status"], "accepted": bool(r["accepted"]),
        "accepted_candidate": r["accepted_candidate"], "updated_at": r["updated_at"],
    } for r in rows]
