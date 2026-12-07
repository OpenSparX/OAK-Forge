"""Mechanical resume brief, next-step guidance, and trajectory digest for campaigns.

All views here are assembled deterministically from on-disk campaign files with no model in the
path. Lists that grow with the campaign give way first and count omissions explicitly; state,
rules and the next step never give way.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import discipline, goal, infra
from .runtime.kernel import digest

SHARED = "shared"
PUBLIC_GATES = {"public_quality_gate": "public_quality", "public_performance_gate": "public_performance"}
DISCIPLINE_GATE = "implement_gate"
FINAL = "E_FINAL_ACCEPTANCE"
RESUME_LIMITS = {"tried": 8, "dead_ends": 5, "untried": 8, "notes": 12, "explored": 5}
RESUME_TRIM = ("explored", "dead_ends", "tried", "untried", "notes")
TEXT_CLIP = 240


def _read(path):
    return json.loads(Path(path).read_text())


def compute_param_diff(params: dict | None, base_params: dict | None) -> dict:
    """Structured parameter diff against a parent or preceding candidate recipe."""
    cur, base = params or {}, base_params or {}
    diff = {}
    for key in sorted(set(cur) | set(base)):
        if cur.get(key) != base.get(key):
            diff[key] = {"from": base.get(key), "to": cur.get(key)}
    return diff


def next_step(campaign, state):
    """What to do now, derived from state alone, for an Agent that remembers nothing."""
    command = lambda operation: "oak-forge infra %s --campaign %s" % (operation, campaign.root)
    active, category = state.get("active_candidate"), state.get("category")
    folder = campaign.root / "candidates" / active if active else campaign.root / SHARED
    failed = (state.get("failed_stages") or [None])[0]
    jobs = "oak-forge jobs --root %s status" % (folder / "runtime")
    budget = state.get("budget") or {}
    step = lambda do, commands=(), read_first=(): {"do": do, "commands": list(commands), "read_first": list(read_first)}
    explore = command("explore") + " --file FILE"
    submit = command("submit") + " --id ID --entry PHASE --file NAME=PATH --hypothesis TEXT"
    successor = state.get("successor")
    drifted = (state.get("integrity") or {}).get("drift")
    if drifted and successor:
        return step("this campaign was continued in a successor campaign: work there",
                    ["oak-forge infra resume --campaign " + successor["campaign"]])
    phases = {campaign.hotfix_phase(entry) for entry in drifted or []}
    if drifted and None not in phases:
        return step("only producer tool files changed (%s): if it is a fix, record it with infra hotfix, which re-pins "
                    "the files with the reason; candidates planned after it use the fixed tool. An open candidate needs "
                    "--rerun. Otherwise restore the files" % ", ".join(sorted(phases)),
                    [command("hotfix") + ' --stage %s --reason "WHAT WAS BROKEN"' % sorted(phases)[0], command("run")],
                    read_first=state["integrity"]["drift"][:3])
    if drifted:
        return step("frozen inputs changed: restore the listed files, or continue in a successor campaign frozen on "
                    "the current files (it keeps the hypotheses, open notes and held-out ledger, and re-measures the "
                    "best candidate first); history stays readable",
                    [command("rebase") + ' --out NEW_CAMPAIGN --reason "WHAT CHANGED"'],
                    read_first=state["integrity"]["drift"][:3])
    if category == "E_STALE_GOAL":
        return step("the bound goal changed: review it and freeze a new campaign")
    status = state.get("status")
    reaffirm = command("submit") + " --reaffirm ID --run"
    carried = campaign._waiting("carried") if status in ("not_started", "paused") and campaign.frozen.get("rebased_from") else []
    if carried and not campaign.outcomes():
        return step("this campaign continues one whose inputs changed. The submissions carried over (%s) were made from "
                    "the old inputs and run only if reaffirmed: submit work made against the current inputs, or "
                    "reaffirm stored bytes you still believe hold. A plain run judges the registered hypotheses"
                    % ", ".join(carried[:5]), [submit + " --run", reaffirm, command("run")])
    if status in ("not_started", "paused"):
        return step("continue the campaign", [command("run")])
    if status == "running":
        if (state.get("coordinator") or {}).get("alive") is False:
            return step("the coordinator is gone while the campaign was running: take it over", [command("run")])
        return step("a coordinator is running: wait, and poll with the cursor instead of re-reading everything",
                    [command("status") + " --since CURSOR"])
    if status == "budget_exhausted" and state.get("holdout_exhausted"):
        return step("the project's held-out budget is spent without an accepted candidate: report what was tried; "
                    "no campaign of this project can read the held-out data again", [command("digest")])
    if status == "budget_exhausted":
        return step("the budget is spent without an accepted candidate: report what was tried; new work needs a new campaign",
                    [command("digest")])
    if status == "completed" and state.get("early_stopped"):
        return step("automatic tuning stopped early (%s): deliver the incumbent with infra deliver. A candidate judged "
                    "after this needs the reason it is worth a held-out read: --past-patience WHY"
                    % state.get("early_stop_reason"),
                    [command("deliver") + " --out DELIVERY.json --artifact NAME=PATH",
                     submit + " --run --past-patience WHY", command("run") + " --only ID --past-patience WHY"])
    if status == "completed":
        deliver = [str(campaign.root / "experience.json")]
        if campaign.frozen["task"].get("objective") and not state.get("closed") and not state.get("budget_exhausted"):
            return step("a candidate is accepted: deliver it with infra deliver, or register an on_accepted hypothesis "
                        "to improve the objective",
                        [command("deliver") + " --out DELIVERY.json --artifact NAME=PATH",
                         command("propose") + " --file FILE", command("run")], deliver)
        return step("a candidate is accepted: deliver it with infra deliver, which checks its receipt and the frozen "
                    "inputs first", [command("deliver") + " --out DELIVERY.json --artifact NAME=PATH"], deliver)
    if category == FINAL and state.get("tuning_open"):
        held = campaign._waiting("registered_before_rejection")
        return step("final evaluation rejected %s and spent one held-out read; %d remain and tuning stays open on public "
                    "feedback only. Do not tune on the final result: explore on development data, register a new "
                    "hypothesis or submit work made outside the campaign (only one registered after the rejection "
                    "can run), then run%s"
                    % (state.get("last_candidate"), max(0, budget.get("holdout_uses", 0) - budget.get("holdout_used", 0)),
                       ". Submissions registered before the rejection (%s) wait: reaffirm one to have it judged"
                       % ", ".join(held[:5]) if held else ""),
                    [command("digest"), explore, command("propose") + " --file FILE", submit + " --run"]
                    + ([reaffirm] if held else []) + [command("run")])
    if category == FINAL and "holdout_uses" in budget:
        return step("final evaluation rejected the candidate and the project's held-out budget is spent: report what "
                    "was tried; do not retry or propose")
    if category == FINAL:
        return step("final evaluation rejected the candidate: tuning is closed, report the result; do not retry or "
                    "propose. A task that declares budget.holdout_uses keeps tuning after a rejection until its reads "
                    "are spent")
    if category == discipline.CATEGORY:
        return step("the implementation was written or reported badly: read the violations, fix them, redo implement",
                    [command("retry-stage") + ' --reason "WHAT WAS FIXED"', command("run")],
                    [str(folder / (DISCIPLINE_GATE + ".json"))])
    if category == infra.NO_OP:
        same = (state.get("same_as") or (campaign.outcomes()[-1:] or [{}])[0].get("same_as"))
        return step("%s produced files byte-identical to those of %s, which was already judged: nothing was measured and "
                    "no held-out data was read. The change did not reach the produced bytes (for example a learning rate "
                    "too small to move any rounded weight): change what the hypothesis produces and register it under a "
                    "new id; the last real public feedback still triggers on_failure hypotheses"
                    % (state.get("last_candidate"), same),
                    [command("digest"), explore, command("propose") + " --file FILE", submit, command("run")])
    if category == "E_CANARY":
        return step("a tool accepted a deliberately broken input: fix the tool (a frozen tool needs a new campaign)",
                    [command("retry-stage") + ' --reason "WHAT WAS FIXED"', command("run")],
                    [str(folder / (str(failed) + ".json"))])
    kind = state.get("failure_class")
    if kind == "infrastructure":
        return step("a tool or the environment failed at stage %s: read its job log, check what it left behind, then retry "
                    "the stage or abandon the candidate" % failed,
                    [jobs, command("retry-stage") + ' --reason "CAUSE AND FIX"',
                     command("resolve") + ' --action abandon-candidate --reason "WHY"', command("run")],
                    campaign._output_log(folder, failed) if failed else [])
    if kind == "coordinator":
        return step("the coordinator could not read its own state; nothing was judged: run again", [command("run")])
    return step("no registered hypothesis fits the last public failure: read the digest, try variants with explore if "
                "useful, register a new hypothesis or submit work made outside the campaign, run",
                [command("digest"), explore, command("propose") + " --file FILE", submit, command("run")])


def _compactions(root, core, task):
    """Ways to shorten the parts of the resume brief that grow with the task, mildest first."""
    warnings = len(core.get("attention", []))
    clip_name = lambda name: name if len(name) <= 60 else name[:59] + "…"

    def gates():
        names = sorted(task["acceptance"]["gates"])
        core["acceptance"]["final_gates"] = {"count": len(names), "first": [clip_name(n) for n in names[:12]],
                                             "see": str(root / "task.json") + " acceptance.gates"}

    def failing():
        if core.get("focus"):
            core["focus"]["failing"] = [
                {"phase": item.get("phase"), "category": item.get("category"),
                 "failed": len(item.get("failed_gates", [])),
                 "first": [clip_name(n) for n in item.get("failed_gates", [])[:3]]}
                for item in core["focus"]["failing"][:3]]
            core["focus"]["see"] = "infra digest"

    def attention():
        if warnings > 2:
            core["attention"] = core["attention"][:2] + ["%d more: see infra status" % (warnings - 2)]

    def fewer_names():
        if isinstance(core["acceptance"]["final_gates"], dict) and "first" in core["acceptance"]["final_gates"]:
            core["acceptance"]["final_gates"]["first"] = core["acceptance"]["final_gates"]["first"][:3]

    def focus_count():
        if core.get("focus"):
            core["focus"] = {"candidate": core["focus"]["candidate"], "failing_phases": len(core["focus"]["failing"]),
                             "see": "infra digest"}

    def attention_count():
        if warnings:
            core["attention"] = ["%d warning(s) about upstream or dependent campaigns: see infra status" % warnings]

    return [("final_gates", gates), ("focus", failing), ("attention", attention), ("gate_names", fewer_names),
            ("focus_count", focus_count), ("attention_count", attention_count)]


def resume_brief(campaign, max_chars=6000):
    """Everything needed to take the campaign over, in a fixed shape and a bounded size."""
    if type(max_chars) is not int or max_chars < 2000:
        raise ValueError("max_chars must be an integer of at least 2000")
    task, state, history = campaign.frozen["task"], campaign.snapshot(check_records=True), campaign.digest()
    clipped = [0]

    def clip(text, limit=TEXT_CLIP):
        if isinstance(text, str) and len(text) > limit:
            clipped[0] += 1
            return text[:limit - 1] + "…"
        return text

    def failing(candidate):
        last = candidate["rounds"][-1]
        found = [{"phase": phase, "category": view.get("category"), "failed_gates": view.get("failed_gates", []),
                  "values": {name: view["values"].get(name) for name in view.get("failed_gates", [])}}
                 for phase, view in last["gates"].items() if view.get("passed") is False]
        written = last.get("discipline") or {}
        if written.get("passed") is False:
            found.insert(0, {"phase": "implement", "category": discipline.CATEGORY,
                             "violations": len(written.get("violations", []))})
        return found

    by_id = {candidate["candidate_id"]: candidate for candidate in history["candidates"]}
    lists = {
        "tried": [{"candidate": c["candidate_id"], "status": c["status"], "technique": c["technique"],
                   "hypothesis": clip(c["hypothesis"]), **({"rationale": clip(c["rationale"])} if "rationale" in c else {}),
                   **({"param_diff": dict(list(c["param_diff"].items())[:4])} if c.get("param_diff") else {}),
                   "rounds": len(c["rounds"]), "failing": failing(c)} for c in reversed(history["candidates"])],
        "dead_ends": [{key: item[key] for key in ("candidate", "round", "technique", "category", "failed_gates")}
                      for item in reversed(history["dead_ends"])],
        "untried": sorted(({"id": p["id"], "hypothesis": clip(p["hypothesis"]), "triggered": p["triggered"],
                            **({"held": p["held"]} if "held" in p else {}),
                            **({"rationale": clip(p["rationale"])} if "rationale" in p else {})}
                           for p in history["not_run"]), key=lambda item: not item["triggered"]),
        "notes": [{key: note[key] for key in ("n", "kind", "text", "candidate", "actor") if key in note}
                  for note in reversed(campaign.notes()) if note["open"]]}
    if history["explorations"]:
        lists["explored"] = [{key: item[key] for key in ("exploration", "id", "technique", "status", "failing")
                              if key in item} for item in reversed(history["explorations"])]
    shown = {name: min(len(items), RESUME_LIMITS[name]) for name, items in lists.items()}
    focus = state.get("active_candidate") or (state.get("best_candidate") or {}).get("candidate_id")
    integrity = state.get("integrity")
    attention = []
    for link in state.get("upstream", []):
        if link.get("reachable") is False:
            attention.append("upstream %s cannot be read at %s" % (link["name"], link["campaign"]))
        elif link["stale"]:
            attention.append("upstream %s now delivers %s; this campaign was measured against %s and its results hold for "
                             "that one only. To follow the upstream, continue in a successor campaign with infra rebase"
                             % (link["name"], link["current_candidate"], link["pinned_candidate"]))
    stale = [item["campaign"] for item in state.get("dependents", []) if item["stale"]]
    if stale:
        attention.append("%d campaign(s) built on an earlier deliverable of this one: %s" % (len(stale), ", ".join(stale[:3])))
    previous, rebased = campaign.frozen.get("predecessor"), campaign.frozen.get("rebased_from")
    core = {
        "view": "resume", "campaign": str(campaign.root), "goal": clip(task["goal"], 400),
        "target": {**{key: clip(task["target"].get(key), 80) for key in ("backend", "soc_model", "sdk_version")},
                   "kind": task["kind"], "scope": task["scope"]},
        "acceptance": {"final_gates": task["acceptance"]["gates"], "objective": task.get("objective")},
        "rules": ["Trust this brief and the files it points to over anything remembered from an earlier conversation"]
                 + campaign.RULES + (infra.DISCIPLINE_RULES if isinstance(task.get("discipline"), dict) else []),
        "state": {**{key: state[key] for key in ("status", "accepted", "accepted_candidate", "active_candidate",
                                                 "last_candidate", "phase", "round", "failure_class", "category",
                                                 "failed_stages", "automatic_replan", "closed", "early_stopped",
                                                 "early_stop_reason") if key in state},
                  "candidates_used": state["budget"]["candidates_used"],
                  "max_candidates": state["budget"]["max_candidates"],
                  **{key: state["budget"][key] for key in ("holdout_used", "holdout_uses") if key in state["budget"]},
                  "wall_seconds_remaining": int(state["budget"]["wall_seconds_remaining"]),
                  **({"integrity": {"ok": False, "drifted": len(integrity.get("drift", [])),
                                    **({"edited_records": len(integrity["records"])} if integrity.get("records") else {})}}
                     if integrity else {})},
        "next": next_step(campaign, state),
        **({"attention": attention} if attention else {}),
        **({"predecessor": {"campaign": previous["campaign"], "dead_ends": len(previous["dead_ends"]),
                            "candidates": len(previous["candidates"]), "see": "infra digest"}} if previous else {}),
        **({"rebased_from": {"drifted": len(rebased["drift"]), "first": [clip(item, 120) for item in rebased["drift"][:2]],
                             "lead": rebased["lead"], **({"stale_lead": rebased["stale_lead"]}
                                                         if rebased.get("stale_lead") else {}),
                             "reason": clip(rebased["reason"], 160),
                             "note": "the predecessor measured other inputs: its results are context, not evidence; "
                                     "a lead hypothesis is re-measured first, and carried submissions run only if "
                                     "reaffirmed"}} if rebased else {}),
        **({"focus": {"candidate": focus, "failing": failing(by_id[focus])}} if focus in by_id else {}),
        "pointers": {"files": ["task.json", "registry.json", "notes.json", "audit.json", "shared/", "candidates/ID/"],
                     "commands": ["infra digest", "infra context --full", "infra note --kind KIND --text TEXT",
                                  "infra explore --file FILE", "infra status --since CURSOR"]}}
    measure = lambda value: len(json.dumps(value, ensure_ascii=False, sort_keys=True))

    def build(compacted=()):
        body = {**core, **{name: items[:shown[name]] for name, items in lists.items()},
                "omitted": {**{name: len(items) - shown[name] for name, items in lists.items()},
                            "clipped_texts": clipped[0], **({"compacted": list(compacted)} if compacted else {})}}
        body["size"] = {"chars": 0, "max_chars": max_chars, "floor": 0, "within": True}
        return body

    def bound(body):
        return measure({**body, "size": {"chars": 10 ** 7, "max_chars": max_chars, "floor": 10 ** 7, "within": False}})

    def fit(compacted):
        for name, items in lists.items():
            shown[name] = min(len(items), RESUME_LIMITS[name])
        body = build(compacted)
        while bound(body) > max_chars and any(shown.values()):
            longest = max((name for name in RESUME_TRIM if name in shown),
                          key=lambda name: (shown[name], -RESUME_TRIM.index(name)))
            shown[longest] -= 1
            body = build(compacted)
        return body

    pristine = json.loads(json.dumps(core))
    steps, compacted = _compactions(campaign.root, core, task), []
    if measure(core["acceptance"]["final_gates"]) > max_chars // 4:
        steps[0][1]()
        compacted.append(steps[0][0])
    body = fit(compacted)
    for name, compact in steps:
        if bound(body) <= max_chars:
            break
        if name not in compacted:
            compact()
            compacted.append(name)
            body = fit(compacted)
    saved, final = dict(shown), json.loads(json.dumps(core))
    core.clear()
    core.update(pristine)
    for _, compact in _compactions(campaign.root, core, task):
        compact()
    shown.update(dict.fromkeys(shown, 0))
    floor = bound(build([name for name, _ in steps]))
    core.clear()
    core.update(final)
    shown.update(saved)
    body = build(compacted)
    body["size"]["floor"] = floor
    for _ in range(4):
        body["size"]["chars"] = measure(body)
        body["size"]["within"] = body["size"]["chars"] <= max_chars
    return body


def _gate_view(root, path, candidate_id):
    value = _read(path)
    view = {key: value[key] for key in ("passed", "category", "failed_gates", "reason", "paired", "calibrated")
            if key in value}
    view["values"] = {name: item.get("value") for name, item in value.get("gates", {}).items()}
    view["verified"] = (value.get("task_sha256") == digest(root / "task.json")
                        and value.get("candidate_id") == candidate_id)
    return view


def _discipline_view(root, path, candidate_id):
    value = _read(path)
    view = {key: value[key] for key in ("passed", "violations", "fallbacks", "report") if key in value}
    view["verified"] = (value.get("task_sha256") == digest(root / "task.json")
                        and value.get("candidate_id") == candidate_id)
    return view


def build_digest(campaign):
    """What every candidate tried and what the public gates said, in one fixed structure."""
    root = campaign.root
    task = campaign.frozen["task"]
    objective = (task.get("objective") or {}).get("metric")
    registry = _read(root / "registry.json").get("proposals", [])
    result = _read(root / "result.json") if (root / "result.json").exists() else {}
    active = result.get("active_candidate")
    outcomes = campaign.outcomes()
    closed = {outcome["candidate_id"]: outcome for outcome in outcomes}
    by_prop = {p["id"]: p for p in registry}
    candidates, curve, dead_ends = [], [], []
    prev_params = None
    for proposal in registry:
        name, folder = proposal["id"], root / "candidates" / proposal["id"]
        if not (folder / "proposal.json").exists():
            continue
        rounds = []
        log = _read(folder / "attempts.json")["log"] if (folder / "attempts.json").exists() else []
        for entry in log:
            gates = {}
            for gate, phase in PUBLIC_GATES.items():
                path = folder / "attempts" / gate / ("a%d" % entry["superseded"].get(gate, 0)) / "outputs" / (gate + ".json")
                if path.exists():
                    gates[phase] = _gate_view(root, path, name)
            path = (folder / "attempts" / DISCIPLINE_GATE / ("a%d" % entry["superseded"].get(DISCIPLINE_GATE, 0))
                    / "outputs" / (DISCIPLINE_GATE + ".json"))
            written = {"discipline": _discipline_view(root, path, name)} if path.exists() else {}
            if gates or written:
                rounds.append({"round": len(rounds) + 1, "gates": gates, **written,
                               "ended_by": {"actor": entry["actor"], "reason": entry["reason"]}})
        current = {phase: _gate_view(root, folder / (gate + ".json"), name)
                   for gate, phase in PUBLIC_GATES.items() if (folder / (gate + ".json")).exists()}
        path = folder / (DISCIPLINE_GATE + ".json")
        written = {"discipline": _discipline_view(root, path, name)} if path.exists() else {}
        if current or written or not rounds:
            rounds.append({"round": len(rounds) + 1, "gates": current, **written})
        outcome = closed.get(name)
        status = ("active" if outcome is None and name == active else
                  "open" if outcome is None else "accepted" if outcome["accepted"]
                  else "abandoned" if "resolution" in outcome else "closed")
        for item in rounds:
            performance = item["gates"].get("public_performance", {})
            value = ((performance.get("paired") or {}).get(objective) or {}).get("value", performance.get("values", {}).get(objective))
            curve.append({"candidate": name, "round": item["round"],
                          "gates_passed": sum(view.get("passed") is True for view in item["gates"].values()),
                          **({"objective": value} if objective else {})})
            for phase, view in item["gates"].items():
                if view.get("category") in (infra.PUBLIC_FAILURES | {infra.NOT_PROMOTED}):
                    dead_ends.append({"candidate": name, "round": item["round"], "technique": proposal["technique"],
                                      "parameters": proposal["parameters"], "phase": phase,
                                      "category": view["category"], "failed_gates": view.get("failed_gates", []),
                                      "values": view["values"]})
        ref_id = proposal.get("diff_from") or proposal.get("parent")
        base_p = by_prop[ref_id]["parameters"] if ref_id in by_prop else prev_params
        pdiff = compute_param_diff(proposal.get("parameters"), base_p) if base_p is not None else {}
        prev_params = proposal.get("parameters") or {}
        candidates.append({"candidate_id": name, "status": status, "hypothesis": proposal["hypothesis"],
                           **({"rationale": proposal["rationale"]} if "rationale" in proposal else {}),
                           "technique": proposal["technique"], "parameters": proposal["parameters"],
                           **({"param_diff": pdiff} if pdiff else {}),
                           **({"parent": proposal["parent"]} if "parent" in proposal else {}),
                           **({"submitted": proposal["submission"]["entry"]} if "submission" in proposal else {}),
                           **({"category": outcome["category"]} if outcome and "category" in outcome else {}),
                           "rounds": rounds})
    stamps = campaign._stamps()
    not_run = [{**{key: proposal[key] for key in ("id", "hypothesis", "rationale", "technique", "on_failure",
                                                  "on_accepted", "parent", "priority") if key in proposal},
                **({"after_holdout_reads": stamps[proposal["id"]]["holdout_used"]}
                   if "holdout_used" in stamps.get(proposal["id"], {}) else {}),
                **({"submitted": proposal["submission"]["entry"], "intact": campaign._submission_intact(proposal)}
                   if "submission" in proposal else {}),
                **({"held": held} if (held := campaign._held(proposal, outcomes, stamps)) else {}),
                "triggered": campaign._triggered(proposal, outcomes, stamps)}
               for proposal in registry if not (root / "candidates" / proposal["id"] / "proposal.json").exists()]
    audit = _read(root / "audit.json")["events"] if (root / "audit.json").exists() else []
    return {"target": {"final_gates": task["acceptance"]["gates"],
                       "public": task["acceptance"].get("public", infra.DEFAULT_PUBLIC),
                       "paired": task["acceptance"].get("paired", {}), "objective": task.get("objective"),
                       **({"discipline": {"glossary": task["discipline"].get("glossary", {}),
                                          "fallbacks": task["discipline"].get("fallbacks", {}),
                                          "tool_fallbacks_in_use": campaign.frozen.get("discipline", {}).get("fallbacks", [])}}
                          if isinstance(task.get("discipline"), dict) else {}),
                       **({"interfaces": [{key: item[key] for key in ("name", "role", "version", "conditions")}
                                          for item in campaign.frozen["interfaces"]]} if campaign.frozen.get("interfaces") else {}),
                       **({"upstream": campaign._upstream_state()} if campaign.frozen.get("upstream") else {})},
            **({"predecessor": campaign.frozen["predecessor"]} if campaign.frozen.get("predecessor") else {}),
            "candidates": candidates, "curve": curve, "dead_ends": dead_ends, "not_run": not_run,
            "explorations": campaign.explorations(),
            "interventions": [{key: event[key] for key in ("action", "stage", "candidate_id", "active_candidate",
                                                           "reason", "actor") if key in event} for event in audit]}
