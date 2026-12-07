"""Durable job state and a controller-independent execution supervisor."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import pathlib
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import threading
import weakref
from typing import Any, Iterator


TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "stale", "interrupted"}
KINDS = {"steer", "observe", "cancel"}
# Variables a job needs to find its interpreter and tools. A job that declares
# env_inherit receives only these patterns plus the names it lists.
ENV_BASE = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "LC_*", "TZ",
            "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "LD_LIBRARY_PATH")
ENV_NEVER = {"OAK_FORGE_API_KEY", "DEEPSEEK_API_KEY"}
# How resources relate, as data. `requires`: a lease that is only valid together with
# others. `implies`: leases added automatically. `yields_to`: wait while another queued
# job wants one of these. The default keeps the original ADB device rules; a runtime
# may be initialized with its own policy.
DEFAULT_POLICY = {"requires": {"adb_sync": ["board"], "adb_control": ["board"]},
                  "implies": {"adb_sync": ["adb_transport"], "adb_control": ["adb_transport"]},
                  "yields_to": {"adb_sync": ["adb_control"]}}


def checked_policy(policy: Any) -> dict[str, Any]:
    if not isinstance(policy, dict) or set(policy) - {"requires", "implies", "yields_to"}:
        raise RuntimeErrorCode("invalid_resource_policy")
    for relation in policy.values():
        if not isinstance(relation, dict) or any(
                not isinstance(names, list) or any(not isinstance(n, str) for n in names)
                for names in relation.values()):
            raise RuntimeErrorCode("invalid_resource_policy")
        for name, names in relation.items():
            safe_name(name, "resource")
            for other in names:
                safe_name(other, "resource")
    return policy
_REGISTRY_LOCK = threading.RLock()
_ROOT_LOCKS: dict[str, Any] = {}
_LEASE_KERNELS: dict[str, Any] = {}
_KERNEL_INSTANCES: Any = weakref.WeakSet()
_TRANSACTION_LOCAL = threading.local()


LEASE_BUSY = 75  # an acquire hook that exits with this (EX_TEMPFAIL) means "nothing free now": wait and retry


class LeaseBusy(Exception):
    def __init__(self, resource: str, retry_s: float):
        super().__init__(resource)
        self.resource, self.retry_s = resource, retry_s
HOOK_KEYS = {"acquire", "release", "renew", "renew_every_s", "timeout_s", "retry_s"}


def checked_hooks(hooks: Any, resources: dict[str, Any] | None = None) -> dict[str, Any]:
    """External lease hooks per resource: commands the runner calls around a job that holds the resource.

    acquire  prints a JSON object on its last line, {"lease_id": str, "env": {NAME: value}?, "expires_at": n?},
             exits LEASE_BUSY when nothing is free (the job keeps waiting), any other non-zero to fail the job
    release  always called once the job's process is gone, with OAK_LEASE_ID
    renew    optional, every renew_every_s seconds while the job runs, with OAK_LEASE_ID"""
    if not isinstance(hooks, dict):
        raise RuntimeErrorCode("invalid_lease_hooks", "lease_hooks maps a resource name to its hooks")
    argv = lambda value: isinstance(value, list) and value and all(isinstance(a, str) and a and "\0" not in a for a in value)
    number = lambda value, low, high: type(value) in (int, float) and low <= value <= high
    for name, spec in hooks.items():
        safe_name(name, "resource")
        if resources is not None and name not in resources:
            raise RuntimeErrorCode("invalid_lease_hooks", "lease hooks for an unconfigured resource: " + name)
        if (not isinstance(spec, dict) or set(spec) - HOOK_KEYS or not argv(spec.get("acquire"))
                or not argv(spec.get("release")) or ("renew" in spec and not argv(spec["renew"]))
                or ("renew" in spec) != ("renew_every_s" in spec)
                or not number(spec.get("renew_every_s", 60), 1, 86400) or not number(spec.get("timeout_s", 60), 1, 3600)
                or not number(spec.get("retry_s", 5), 0.1, 3600)):
            raise RuntimeErrorCode("invalid_lease_hooks", "hooks for %s: acquire and release argv; renew with "
                                   "renew_every_s; timeout_s 1..3600, retry_s 0.1..3600" % name)
    return hooks


def _after_fork_child() -> None:
    """Never unlock a parent's inherited flock open-file-description in a child."""
    global _REGISTRY_LOCK, _ROOT_LOCKS, _LEASE_KERNELS, _TRANSACTION_LOCAL
    for instance in list(_KERNEL_INSTANCES):
        fd = getattr(instance, "_db_lock_fd", None)
        if fd is not None:
            os.close(fd)
            instance._db_lock_fd = None
        instance._db_lock_pid = -1
        instance._local_lock = None
    _REGISTRY_LOCK = threading.RLock()
    _ROOT_LOCKS = {}
    _LEASE_KERNELS = {}
    _TRANSACTION_LOCAL = threading.local()


os.register_at_fork(after_in_child=_after_fork_child)


def _root_lock(root: pathlib.Path) -> Any:
    with _REGISTRY_LOCK:
        return _ROOT_LOCKS.setdefault(str(root), threading.RLock())


def _lease_kernel(root: str) -> Any:
    path = str(pathlib.Path(root).resolve())
    with _REGISTRY_LOCK:
        value = _LEASE_KERNELS.get(path)
        if value is None or value._closed:
            value = Kernel(path)
            _LEASE_KERNELS[path] = value
        return value


class RuntimeErrorCode(RuntimeError):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(code + (": " + detail if detail else ""))
        self.code = code


def encoded(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha(value: Any) -> str:
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def digest(path: str | pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(4 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fsync_dir(path: pathlib.Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path: pathlib.Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(encoded(value) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
        fsync_dir(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def boot_id() -> str:
    return pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def host_identity() -> dict[str, str]:
    machine = pathlib.Path("/etc/machine-id")
    return {"hostname": socket.gethostname(), "machine_id_sha256": hashlib.sha256(
        machine.read_bytes() if machine.exists() else socket.gethostname().encode()).hexdigest()}


def owner(pid: int | None = None) -> dict[str, Any]:
    pid = os.getpid() if pid is None else int(pid)
    # comm may contain spaces and parentheses; fields following its final ')' start at field 3.
    stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    rest = stat.rsplit(")", 1)[1].split()
    return {"pid": pid, "starttime": int(rest[19]), "boot_id": boot_id(),
            "state": rest[0], "pgid": int(rest[2]), "sid": int(rest[3])}


def alive(record: dict[str, Any] | None) -> bool:
    if not record:
        return False
    try:
        current = owner(record["pid"])
        return all(current[k] == record[k] for k in ("pid", "starttime", "boot_id")) and current["state"] != "Z"
    except (OSError, ValueError, KeyError, ProcessLookupError):
        return False


def inherited(name: str, patterns: list[str] | None) -> bool:
    """Whether a job may inherit this variable; a trailing * matches a prefix. None keeps the legacy denylist."""
    if name.startswith("NPU_RUNTIME_") or name in ENV_NEVER:
        return False
    return patterns is None or any(name == p or (p.endswith("*") and name.startswith(p[:-1])) for p in patterns)


def read_json(path: pathlib.Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def safe_name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or value in {".", ".."} or len(value) > 160 or any(
            c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._" for c in value):
        raise RuntimeErrorCode("invalid_" + label)
    return value


def absolute(value: Any, label: str) -> str:
    if not isinstance(value, str) or not pathlib.Path(value).is_absolute():
        raise RuntimeErrorCode("absolute_path_required", label)
    return str(pathlib.Path(value))


class Kernel:
    """All state mutations serialize on a single-host NAS flock and SQL transaction."""

    @classmethod
    def initialize(cls, root: str, resources: dict[str, str] | None = None,
                   serial: str = "unspecified", policy: dict[str, Any] | None = None,
                   lease_hooks: dict[str, Any] | None = None) -> "Kernel":
        directory = pathlib.Path(absolute(root, "root"))
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(directory / "initialization.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            config = directory / "config.json"
            wanted = {"schema_version": 1, "host": host_identity(), "serial": serial,
                      "resources": {safe_name(k, "resource"): absolute(v, "resource")
                                    for k, v in (resources or {}).items()}}
            if policy is not None:
                wanted["policy"] = checked_policy(policy)
            if lease_hooks:
                wanted["lease_hooks"] = checked_hooks(lease_hooks, wanted["resources"])
            if config.exists() and lease_hooks is not None and read_json(config).get("lease_hooks", {}) != (lease_hooks or {}):
                raise RuntimeErrorCode("lease_hooks_config_immutable")
            if config.exists():
                old = read_json(config)
                if old["host"] != wanted["host"]:
                    raise RuntimeErrorCode("host_mismatch")
                if resources is not None and old["resources"] != wanted["resources"]:
                    raise RuntimeErrorCode("resource_config_immutable")
                if policy is not None and old.get("policy", DEFAULT_POLICY) != policy:
                    raise RuntimeErrorCode("policy_config_immutable")
                if old["serial"] != serial:
                    raise RuntimeErrorCode("serial_config_immutable")
            else:
                atomic_json(config, wanted)
        runtime = cls(str(directory))
        with runtime.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, current_attempt TEXT, created REAL);
                CREATE TABLE IF NOT EXISTS candidates(
                  id TEXT, revision INTEGER, task_id TEXT, manifest TEXT, manifest_sha TEXT,
                  PRIMARY KEY(id,revision));
                CREATE TABLE IF NOT EXISTS heads(id TEXT PRIMARY KEY, revision INTEGER);
                CREATE TABLE IF NOT EXISTS attempts(
                  id TEXT PRIMARY KEY, task_id TEXT, candidate_id TEXT, revision INTEGER,
                  job_id TEXT UNIQUE, status TEXT, created REAL);
                CREATE TABLE IF NOT EXISTS stage_heads(
                  task_id TEXT, stage_id TEXT, current_attempt TEXT,
                  PRIMARY KEY(task_id,stage_id));
                CREATE TABLE IF NOT EXISTS jobs(
                  id TEXT PRIMARY KEY, spec TEXT NOT NULL, spec_sha TEXT NOT NULL,
                  status TEXT NOT NULL, created REAL, updated REAL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events(
                  seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, kind TEXT,
                  job_id TEXT, value TEXT);
                CREATE TABLE IF NOT EXISTS outbox(
                  id TEXT PRIMARY KEY, kind TEXT, job_id TEXT, payload TEXT,
                  status TEXT, created REAL, acked REAL);
                CREATE TABLE IF NOT EXISTS artifacts(
                  id TEXT PRIMARY KEY, job_id TEXT, path TEXT, sha256 TEXT, bytes INTEGER,
                  candidate_id TEXT, revision INTEGER, created REAL);
            """)
            # Additive migration: old jobs belong to default stage. Existing heads
            # are never changed by a later initialize or a running old supervisor.
            for row in list(db.execute("SELECT spec FROM jobs ORDER BY created DESC")):
                spec = json.loads(row["spec"])
                db.execute("INSERT OR IGNORE INTO stage_heads VALUES(?,?,?)",
                           (spec["task_id"], spec.get("stage_id", "default"), spec["attempt_id"]))
        fsync_dir(directory)
        return runtime

    def __init__(self, root: str):
        self._db_lock_fd = None
        self._db_lock_pid = os.getpid()
        self._closed = False
        self.root = pathlib.Path(absolute(root, "root"))
        self.config = read_json(self.root / "config.json")
        if not self.config:
            raise RuntimeErrorCode("not_initialized")
        if self.config["host"] != host_identity():
            raise RuntimeErrorCode("host_mismatch", "Only the pinned host may open this runtime")
        self._local_lock = _root_lock(self.root)
        self._open_lock_fd()
        _KERNEL_INSTANCES.add(self)

    def _open_lock_fd(self) -> int:
        if self._closed:
            raise RuntimeErrorCode("kernel_closed")
        if self._db_lock_pid != os.getpid():
            if self._db_lock_fd is not None:
                os.close(self._db_lock_fd)
            self._db_lock_fd = None
            self._local_lock = _root_lock(self.root)
            self._db_lock_pid = os.getpid()
        if self._db_lock_fd is None:
            # Lock files are immutable runtime infrastructure. No APPEND, and no
            # NFS OPEN RPC on every status poll or transaction.
            self._db_lock_fd = os.open(self.root / "database.lock",
                                       os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        return self._db_lock_fd

    def close(self) -> None:
        if self._closed:
            return
        if self._db_lock_pid != os.getpid():
            if self._db_lock_fd is not None:
                os.close(self._db_lock_fd)
            self._db_lock_fd = None
            self._db_lock_pid = os.getpid()
            self._closed = True
            return
        with self._local_lock:
            if str(self.root) in getattr(_TRANSACTION_LOCAL, "roots", set()):
                raise RuntimeErrorCode("cannot_close_active_transaction")
            if self._db_lock_fd is not None:
                os.close(self._db_lock_fd)
                self._db_lock_fd = None
            self._closed = True

    def __del__(self) -> None:
        # Do not acquire Python locks during interpreter shutdown.
        fd = getattr(self, "_db_lock_fd", None)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            self._db_lock_fd = None

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        # A local thread lock is required because flock is tied to the cached
        # open-file-description and cannot serialize two threads using that FD.
        self._open_lock_fd()
        with self._local_lock:
            active = getattr(_TRANSACTION_LOCAL, "roots", set())
            if str(self.root) in active:
                raise RuntimeErrorCode("nested_transaction_not_supported")
            fd = self._open_lock_fd()
            fcntl.flock(fd, fcntl.LOCK_EX)
            active = set(active)
            active.add(str(self.root))
            _TRANSACTION_LOCAL.roots = active
            db = None
            committed = False
            try:
                db = sqlite3.connect(self.root / "state.sqlite", timeout=10, isolation_level=None)
                db.row_factory = sqlite3.Row
                mode = db.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
                if mode.lower() != "delete":
                    raise RuntimeErrorCode("unsafe_journal_mode", mode)
                db.execute("PRAGMA synchronous=FULL")
                db.execute("PRAGMA busy_timeout=10000")
                db.execute("BEGIN IMMEDIATE")
                yield db
                if db.in_transaction:
                    db.execute("COMMIT")
                committed = True
            except BaseException:
                if db is not None and db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            finally:
                try:
                    if db is not None:
                        db.close()
                    if committed:
                        fsync_dir(self.root)
                finally:
                    active.remove(str(self.root))
                    _TRANSACTION_LOCAL.roots = active
                    fcntl.flock(fd, fcntl.LOCK_UN)

    @contextlib.contextmanager
    def reading(self) -> Iterator[sqlite3.Connection]:
        """A read-only view under a shared lock: no write transaction, no directory fsync.

        Status polls and event reads coexist; writers still take the exclusive lock,
        so a reader never observes a transaction in progress.
        """
        self._open_lock_fd()
        with self._local_lock:
            active = getattr(_TRANSACTION_LOCAL, "roots", set())
            if str(self.root) in active:
                raise RuntimeErrorCode("nested_transaction_not_supported")
            fd = self._open_lock_fd()
            fcntl.flock(fd, fcntl.LOCK_SH)
            active = set(active)
            active.add(str(self.root))
            _TRANSACTION_LOCAL.roots = active
            db = None
            try:
                db = sqlite3.connect(self.root / "state.sqlite", timeout=10, isolation_level=None)
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA busy_timeout=10000")
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                yield db
            finally:
                try:
                    if db is not None:
                        db.close()
                finally:
                    active.remove(str(self.root))
                    _TRANSACTION_LOCAL.roots = active
                    fcntl.flock(fd, fcntl.LOCK_UN)

    @staticmethod
    def event(db: sqlite3.Connection, kind: str, job_id: str | None, value: Any) -> int:
        cursor = db.execute("INSERT INTO events(at,kind,job_id,value) VALUES(?,?,?,?)",
                            (time.time(), kind, job_id, encoded(value)))
        return int(cursor.lastrowid)

    def _get(self, db: sqlite3.Connection, job_id: str) -> dict[str, Any]:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise RuntimeErrorCode("unknown_job", job_id)
        result = dict(row)
        result["spec"] = json.loads(result["spec"])
        result["data"] = json.loads(result["data"])
        return result

    def _save(self, db: sqlite3.Connection, row: dict[str, Any], status: str | None = None) -> None:
        if status:
            row["status"] = status
        db.execute("UPDATE jobs SET status=?,updated=?,data=? WHERE id=?",
                   (row["status"], time.time(), encoded(row["data"]), row["id"]))

    def register_candidate(self, candidate_id: str, task_id: str, revision: int,
                           manifest: dict[str, Any]) -> dict[str, Any]:
        safe_name(candidate_id, "candidate")
        safe_name(task_id, "task")
        if not isinstance(revision, int) or revision < 1:
            raise RuntimeErrorCode("invalid_revision")
        # Hash all declared immutable inputs before committing a revision.
        for artifact in manifest.get("artifacts", []):
            path = absolute(artifact["path"], "artifact")
            if digest(path) != artifact["sha256"]:
                raise RuntimeErrorCode("artifact_hash_mismatch", path)
        value_sha = sha(manifest)
        with self.transaction() as db:
            previous = db.execute("SELECT * FROM candidates WHERE id=? AND revision=?",
                                  (candidate_id, revision)).fetchone()
            head = db.execute("SELECT revision FROM heads WHERE id=?", (candidate_id,)).fetchone()
            if previous:
                if previous["manifest_sha"] != value_sha or previous["task_id"] != task_id:
                    raise RuntimeErrorCode("candidate_revision_conflict")
                if head["revision"] != revision:
                    raise RuntimeErrorCode("stale_revision")
                return dict(previous)
            if head and revision != head["revision"] + 1:
                raise RuntimeErrorCode("nonsequential_revision")
            db.execute("INSERT OR IGNORE INTO tasks VALUES(?,?,?)", (task_id, None, time.time()))
            db.execute("INSERT INTO candidates VALUES(?,?,?,?,?)",
                       (candidate_id, revision, task_id, encoded(manifest), value_sha))
            db.execute("INSERT INTO heads VALUES(?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision",
                       (candidate_id, revision))
            self.event(db, "candidate.registered", None, {"candidate_id": candidate_id,
                       "task_id": task_id, "revision": revision, "manifest_sha": value_sha})
        return {"candidate_id": candidate_id, "revision": revision, "manifest_sha": value_sha}

    def _current(self, db: sqlite3.Connection, spec: dict[str, Any]) -> bool:
        if not spec.get("candidate_id"):
            return True
        row = db.execute("SELECT revision FROM heads WHERE id=?", (spec["candidate_id"],)).fetchone()
        return bool(row and row["revision"] == spec["revision"])

    def _attempt_current(self, db: sqlite3.Connection, spec: dict[str, Any]) -> bool:
        stage = db.execute("SELECT current_attempt FROM stage_heads WHERE task_id=? AND stage_id=?",
                           (spec["task_id"], spec.get("stage_id", "default"))).fetchone()
        if stage:
            return stage[0] == spec["attempt_id"]
        task = db.execute("SELECT current_attempt FROM tasks WHERE id=?", (spec["task_id"],)).fetchone()
        return bool(task and task[0] == spec["attempt_id"])

    def normalize(self, spec: dict[str, Any]) -> dict[str, Any]:
        result = dict(spec)
        for name in ("job_id", "task_id"):
            result[name] = safe_name(result.get(name), name)
        result["attempt_id"] = safe_name(result.get("attempt_id", result["job_id"]), "attempt")
        if "stage_id" in result:
            result["stage_id"] = safe_name(result["stage_id"], "stage")
        argv = result.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and "\0" not in a for a in argv):
            raise RuntimeErrorCode("argv_array_required")
        result["cwd"] = absolute(result["cwd"], "cwd")
        result["env"] = result.get("env", {})
        if not isinstance(result["env"], dict) or not all(
                isinstance(k, str) and isinstance(v, str) and "\0" not in k + v
                for k, v in result["env"].items()):
            raise RuntimeErrorCode("invalid_environment")
        if any(k.startswith("NPU_RUNTIME_") for k in result["env"]):
            raise RuntimeErrorCode("reserved_environment")
        if "env_inherit" in result:
            names = result["env_inherit"]
            if not isinstance(names, list) or any(not isinstance(n, str) or not n or "\0" in n or "=" in n for n in names):
                raise RuntimeErrorCode("invalid_env_inherit")
            result["env_inherit"] = sorted(set(names))
        requested = result.get("resources", [])
        if not isinstance(requested, list) or any(name not in self.config["resources"] for name in requested):
            raise RuntimeErrorCode("unknown_resource")
        policy = self.config.get("policy", DEFAULT_POLICY)
        for name in list(requested):
            missing = [n for n in policy.get("requires", {}).get(name, []) if n not in requested]
            if missing:
                raise RuntimeErrorCode("resource_requires_lease", name + " needs " + ",".join(missing))
            for extra in policy.get("implies", {}).get(name, []):
                if extra not in self.config["resources"]:
                    raise RuntimeErrorCode("implied_resource_not_configured", extra)
                requested = requested + [extra]
        result["resources"] = sorted(set(requested))
        result["timeout_s"] = float(result.get("timeout_s", 7200))
        if not 0 < result["timeout_s"] <= 7 * 86400:
            raise RuntimeErrorCode("invalid_timeout")
        if "queue_timeout_s" in result:
            # How long the job may wait for its leases; a job that never started has no side effects.
            result["queue_timeout_s"] = float(result["queue_timeout_s"])
            if not 0 < result["queue_timeout_s"] <= 7 * 86400:
                raise RuntimeErrorCode("invalid_queue_timeout")
        if result.get("candidate_id"):
            safe_name(result["candidate_id"], "candidate")
            if not isinstance(result.get("revision"), int):
                raise RuntimeErrorCode("revision_required")
        if "cpu_affinity" in result:
            cpus = result["cpu_affinity"]
            if not isinstance(cpus, list) or not cpus or any(not isinstance(x, int) or x < 0 for x in cpus):
                raise RuntimeErrorCode("invalid_cpu_affinity")
        return result

    def submit(self, spec: dict[str, Any], launch: bool = True) -> dict[str, Any]:
        spec = self.normalize(spec)
        specification_sha = sha(spec)
        job_id = spec["job_id"]
        with self.transaction() as db:
            previous = db.execute("SELECT spec_sha FROM jobs WHERE id=?", (job_id,)).fetchone()
            if previous:
                if previous["spec_sha"] != specification_sha:
                    raise RuntimeErrorCode("job_id_conflict", job_id)
            else:
                if not self._current(db, spec):
                    raise RuntimeErrorCode("stale_revision")
                if spec.get("candidate_id"):
                    candidate = db.execute("SELECT task_id FROM candidates WHERE id=? AND revision=?",
                                           (spec["candidate_id"], spec["revision"])).fetchone()
                    if candidate["task_id"] != spec["task_id"]:
                        raise RuntimeErrorCode("candidate_task_mismatch")
                now = time.time()
                db.execute("INSERT OR IGNORE INTO tasks VALUES(?,?,?)", (spec["task_id"], None, now))
                db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                           (spec["attempt_id"], spec["task_id"], spec.get("candidate_id"),
                            spec.get("revision"), job_id, "queued", now))
                db.execute("UPDATE tasks SET current_attempt=? WHERE id=?",
                           (spec["attempt_id"], spec["task_id"]))
                db.execute("INSERT INTO stage_heads VALUES(?,?,?) ON CONFLICT(task_id,stage_id) "
                           "DO UPDATE SET current_attempt=excluded.current_attempt",
                           (spec["task_id"], spec.get("stage_id", "default"), spec["attempt_id"]))
                db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?)",
                           (job_id, encoded(spec), specification_sha, "queued", now, now, "{}"))
                db.execute("INSERT INTO outbox VALUES(?,?,?,?,?,?,?)",
                           ("launch:" + job_id, "launch", job_id, "{}", "pending", now, None))
                self.event(db, "job.submitted", job_id, {"spec_sha": specification_sha,
                           "task_id": spec["task_id"], "attempt_id": spec["attempt_id"]})
        if launch:
            self.launch(job_id)
        return self.status(job_id)

    def launch(self, job_id: str) -> None:
        row = self.status(job_id)
        if row["status"] not in {"queued", "launching"}:
            return
        directory = self.root / "jobs" / safe_name(job_id, "job")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(directory / "runner.log", "ab", buffering=0) as log:
            # This supervisor deliberately has no pipe/PTY tied to the controller.
            supervisor = subprocess.Popen([sys.executable, str(pathlib.Path(__file__).with_name("entry.py")),
                              "--root", str(self.root), "_run", job_id],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True, close_fds=True)
            # Reap while this client lives, without keeping it alive. If the
            # client exits, the detached supervisor is adopted by the OS.
            threading.Thread(target=supervisor.wait, daemon=True).start()

    def status(self, job_id: str | None = None) -> Any:
        with self.reading() as db:
            if job_id is None:
                return [self._get(db, row["id"]) for row in db.execute("SELECT id FROM jobs ORDER BY created")]
            result = self._get(db, safe_name(job_id, "job"))
            result["current_revision"] = self._current(db, result["spec"])
            result["task_latest_attempt"] = db.execute(
                "SELECT current_attempt FROM tasks WHERE id=?", (result["spec"]["task_id"],)).fetchone()[0]
            stage = db.execute("SELECT current_attempt FROM stage_heads WHERE task_id=? AND stage_id=?",
                               (result["spec"]["task_id"], result["spec"].get("stage_id", "default"))).fetchone()
            result["current_attempt"] = stage[0] if stage else result["task_latest_attempt"]
            result["runner_alive"] = alive(result["data"].get("runner"))
            result["child_alive"] = alive(result["data"].get("child"))
            return result

    def events(self, after: int = 0, job_id: str | None = None) -> list[dict[str, Any]]:
        with self.reading() as db:
            where, args = ("seq>?", [after]) if job_id is None else ("seq>? AND job_id=?", [after, job_id])
            return [{**dict(r), "value": json.loads(r["value"])} for r in db.execute(
                "SELECT * FROM events WHERE " + where + " ORDER BY seq LIMIT 2000", args)]

    def message(self, kind: str, job_id: str, message_id: str,
                payload: dict[str, Any]) -> dict[str, Any]:
        if kind not in KINDS:
            raise RuntimeErrorCode("invalid_message_kind")
        if not isinstance(payload, dict):
            raise RuntimeErrorCode("message_payload_object_required")
        safe_name(message_id, "message")
        # Messages are data and cannot change candidates, argv or acceptance thresholds.
        receipt = "message:" + message_id
        value = encoded({"kind": kind, "payload": payload})
        with self.transaction() as db:
            row = self._get(db, job_id)
            previous = db.execute("SELECT * FROM outbox WHERE id=?", (receipt,)).fetchone()
            if previous:
                if previous["payload"] != value or previous["job_id"] != job_id:
                    raise RuntimeErrorCode("message_id_conflict")
                return dict(previous)
            now = time.time()
            db.execute("INSERT INTO outbox VALUES(?,?,?,?,?,?,?)",
                       (receipt, kind, job_id, value, "pending", now, None))
            seq = self.event(db, "message." + kind, job_id, {"message_id": message_id, "payload": payload})
            terminal_cancel = kind == "cancel" and row["status"] in TERMINAL
            if kind == "cancel" and not terminal_cancel:
                row["data"]["cancel_requested"] = {"message_id": message_id, "at": now, "reason": payload.get("reason", "")}
                self._save(db, row)
            if kind == "observe" or terminal_cancel:
                db.execute("UPDATE outbox SET status='acked',acked=? WHERE id=?", (now, receipt))
        return {"id": receipt, "event_seq": seq, "status": "acked" if kind == "observe" or terminal_cancel else "pending"}

    def cancel(self, job_id: str, message_id: str, reason: str = "") -> dict[str, Any]:
        return self.message("cancel", job_id, message_id, {"reason": reason})

    def acknowledge_steering(self, job_id: str, message_ids: list[str]) -> None:
        with self.transaction() as db:
            self._get(db, job_id)
            for message_id in message_ids:
                result = db.execute("UPDATE outbox SET status='acked',acked=? WHERE id=? AND job_id=? AND kind='steer'",
                                    (time.time(), "message:" + message_id, job_id))
                if result.rowcount:
                    self.event(db, "message.steer.acked", job_id, {"message_id": message_id})

    def pending_steering(self, job_id: str) -> list[dict[str, Any]]:
        with self.reading() as db:
            return [{**dict(r), "payload": json.loads(r["payload"])} for r in db.execute(
                "SELECT * FROM outbox WHERE job_id=? AND kind='steer' AND status='pending' ORDER BY created,id",
                (job_id,))]

    def tail(self, job_id: str, offset: int = 0, limit: int = 65536) -> dict[str, Any]:
        self.status(job_id)
        path = self.root / "jobs" / job_id / "output.log"
        if not path.exists():
            return {"job_id": job_id, "offset": offset, "next_offset": offset, "text": ""}
        with open(path, "rb") as f:
            f.seek(max(0, offset))
            data = f.read(min(max(1, limit), 1 << 20))
            end = f.tell()
        return {"job_id": job_id, "offset": offset, "next_offset": end,
                "text": data.decode(errors="replace")}

    def artifact(self, job_id: str, artifact_id: str, path: str, expected_sha: str | None = None) -> dict[str, Any]:
        safe_name(artifact_id, "artifact")
        artifact_path = pathlib.Path(absolute(path, "artifact")).resolve()
        if not artifact_path.is_relative_to(self.root.resolve().parent):
            raise RuntimeErrorCode("artifact_outside_experiment")
        actual = digest(artifact_path)
        if expected_sha and actual != expected_sha:
            raise RuntimeErrorCode("artifact_hash_mismatch")
        result = {"id": artifact_id, "job_id": job_id, "path": str(artifact_path),
                  "sha256": actual, "bytes": artifact_path.stat().st_size}
        with self.transaction() as db:
            row = self._get(db, job_id)
            if not self._current(db, row["spec"]):
                raise RuntimeErrorCode("stale_revision")
            stage = db.execute("SELECT current_attempt FROM stage_heads WHERE task_id=? AND stage_id=?",
                               (row["spec"]["task_id"], row["spec"].get("stage_id", "default"))).fetchone()
            current = stage[0] if stage else db.execute(
                "SELECT current_attempt FROM tasks WHERE id=?", (row["spec"]["task_id"],)).fetchone()[0]
            if current != row["spec"]["attempt_id"]:
                raise RuntimeErrorCode("stale_attempt")
            existing = db.execute("SELECT * FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
            if existing:
                if any(existing[k] != result[k] for k in result):
                    raise RuntimeErrorCode("artifact_id_conflict")
                return dict(existing)
            db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?,?,?)",
                       tuple(result[k] for k in ("id", "job_id", "path", "sha256", "bytes")) +
                       (row["spec"].get("candidate_id"), row["spec"].get("revision"), time.time()))
            self.event(db, "artifact.registered", job_id, result)
        return result

    def reconcile(self) -> list[dict[str, Any]]:
        to_launch, to_release = [], []
        with self.transaction() as db:
            for saved in list(db.execute("SELECT id FROM jobs WHERE status NOT IN ('succeeded','failed','cancelled','timed_out','stale','interrupted')")):
                row = self._get(db, saved["id"])
                if alive(row["data"].get("runner")):
                    continue
                directory = self.root / "jobs" / row["id"]
                directory.mkdir(parents=True, exist_ok=True)
                with open(directory / "runner.lock", "a+") as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    if row["status"] in {"queued", "launching"}:
                        to_launch.append(row["id"])
                    elif alive(row["data"].get("child") or read_json(directory / "child-owner.json")):
                        row["data"]["reconciliation"] = "runner missing; owned child still alive; no automatic replay"
                        self._save(db, row, "orphaned")
                        self.event(db, "job.orphaned", row["id"], row["data"]["reconciliation"])
                    else:
                        row["data"]["reconciliation"] = "runner and child absent; external result uncertain; no automatic replay"
                        self._save(db, row, "interrupted")
                        db.execute("UPDATE attempts SET status='interrupted' WHERE job_id=?", (row["id"],))
                        self.event(db, "job.interrupted", row["id"], row["data"]["reconciliation"])
                        if row["data"].get("external_leases") and not row["data"].get("external_released"):
                            # The runner died holding pool leases and nothing runs on them any more.
                            to_release.append((row["id"], row["data"]["external_leases"]))
        for job_id, leases in to_release:
            self._release_all(job_id, leases, "reconcile")
        for job_id in to_launch:
            self.launch(job_id)
        return self.status()

    def _cancelled(self, job_id: str) -> bool:
        return bool(self.status(job_id)["data"].get("cancel_requested"))

    # --- external leases (lease_hooks) ---------------------------------------------

    def _hook(self, job_id: str, name: str, hook: dict[str, Any], action: str,
              lease: dict[str, Any] | None = None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in ENV_NEVER and not k.startswith("NPU_RUNTIME_")}
        env.update({"OAK_LEASE_RESOURCE": name, "OAK_LEASE_JOB_ID": job_id, "OAK_LEASE_ACTION": action,
                    **({"OAK_LEASE_ID": lease["lease_id"]} if lease else {})})
        return subprocess.run(hook[action], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=hook.get("timeout_s", 60), check=False)

    def _acquire_external(self, job_id: str, name: str, hook: dict[str, Any]) -> dict[str, Any]:
        try:
            proc = self._hook(job_id, name, hook, "acquire")
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeErrorCode("lease_hook_failed", "%s acquire: %s" % (name, error)) from None
        if proc.returncode == LEASE_BUSY:
            raise LeaseBusy(name, hook.get("retry_s", 5))
        if proc.returncode != 0:
            raise RuntimeErrorCode("lease_hook_failed", "%s acquire exited %d: %s"
                                   % (name, proc.returncode, proc.stderr.strip()[-400:]))
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        try:
            value = json.loads(lines[-1]) if lines else None
        except ValueError as error:
            raise RuntimeErrorCode("lease_hook_failed", "%s acquire printed no JSON object: %s" % (name, error)) from None
        env = value.get("env", {}) if isinstance(value, dict) else None
        if (not isinstance(value, dict) or not isinstance(value.get("lease_id"), str) or not value["lease_id"]
                or not isinstance(env, dict) or any(not isinstance(k, str) or not isinstance(v, str) or not k
                                                    or k.startswith("NPU_RUNTIME_") or "\0" in k + v for k, v in env.items())):
            raise RuntimeErrorCode("lease_hook_failed", "%s acquire must print {\"lease_id\": str, \"env\": {NAME: str}}"
                                   % name)
        expires = value.get("expires_at")
        return {"lease_id": value["lease_id"], "env": env, "acquired_at": time.time(),
                **({"expires_at": expires} if type(expires) in (int, float) else {})}

    def _external(self, job_id: str, spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Acquire the external lease of every hooked resource of the job; all or none."""
        hooks = self.config.get("lease_hooks") or {}
        leases: dict[str, dict[str, Any]] = {}
        try:
            for name in spec["resources"]:
                if name in hooks:
                    leases[name] = self._acquire_external(job_id, name, hooks[name])
        except BaseException:
            for name, lease in leases.items():
                self._after_hook(job_id, name, lease, "release")
            raise
        return leases

    def _after_hook(self, job_id: str, name: str, lease: dict[str, Any], action: str) -> bool:
        """Run a release or renew hook. Its failure is recorded as an event and never changes the job's outcome."""
        hook = (self.config.get("lease_hooks") or {}).get(name)
        if not hook or action not in hook:
            return True
        try:
            proc = self._hook(job_id, name, hook, action, lease)
            ok, detail = proc.returncode == 0, proc.stderr.strip()[-400:]
        except (OSError, subprocess.SubprocessError) as error:
            ok, detail = False, str(error)
        if not ok:
            with self.transaction() as db:
                self.event(db, "lease.%s_failed" % action, job_id,
                           {"resource": name, "lease_id": lease["lease_id"], "detail": detail})
        return ok

    def _release_all(self, job_id: str, leases: dict[str, dict[str, Any]], where: str) -> None:
        released = {name: self._after_hook(job_id, name, lease, "release") for name, lease in leases.items()}
        with self.transaction() as db:
            row = self._get(db, job_id)
            row["data"]["external_released"] = {"at": time.time(), "by": where, "ok": released}
            self._save(db, row)

    def _acquire(self, job_id: str, spec: dict[str, Any]) -> tuple[list[tuple[str, int]], dict[str, dict[str, Any]]]:
        # Retry the whole set, releasing partial acquisitions: control priority must
        # never retain board while waiting for a control job that itself needs board.
        # External leases are taken after the lock files, and given back with them when busy.
        names = sorted(spec["resources"], key=lambda name: self.config["resources"][name])
        policy = self.config.get("policy", DEFAULT_POLICY)
        yields = {other for name in names for other in policy.get("yields_to", {}).get(name, [])}
        deadline = time.monotonic() + spec["queue_timeout_s"] if "queue_timeout_s" in spec else None
        told_busy = False
        while True:
            held: list[tuple[str, int]] = []
            if self._cancelled(job_id):
                raise RuntimeErrorCode("cancelled_while_queued")
            if deadline is not None and time.monotonic() >= deadline:
                raise RuntimeErrorCode("resource_wait_timeout")
            with self.reading() as db:
                if not self._current(db, spec):
                    raise RuntimeErrorCode("stale_revision")
                if not self._attempt_current(db, spec):
                    raise RuntimeErrorCode("stale_attempt")
            if yields:
                with self.reading() as db:
                    waiting = [json.loads(r["spec"]) for r in db.execute(
                        "SELECT spec FROM jobs WHERE status IN ('queued','launching','waiting_resources') AND id<>?", (job_id,))]
                if any(yields & set(x["resources"]) for x in waiting):
                    time.sleep(0.1)
                    continue
            try:
                for name in names:
                    path = pathlib.Path(self.config["resources"][name])
                    path.parent.mkdir(parents=True, exist_ok=True)
                    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BaseException:
                        os.close(fd)
                        raise
                    held.append((name, fd))
            except BlockingIOError:
                for _, fd in held:
                    os.close(fd)
                time.sleep(0.1)
                continue
            except BaseException:
                for _, fd in held:
                    os.close(fd)
                raise
            try:
                return held, self._external(job_id, spec)
            except LeaseBusy as busy:
                for _, fd in held:
                    os.close(fd)
                if not told_busy:
                    told_busy = True
                    with self.transaction() as db:
                        self.event(db, "job.lease_busy", job_id, {"resource": busy.resource, "retry_s": busy.retry_s})
                time.sleep(busy.retry_s)
            except BaseException:
                for _, fd in held:
                    os.close(fd)
                raise

    def _finish(self, job_id: str, status: str, details: dict[str, Any]) -> None:
        with self.transaction() as db:
            row = self._get(db, job_id)
            if (not self._current(db, row["spec"]) or not self._attempt_current(db, row["spec"])) and status != "cancelled":
                details["pre_stale_status"] = status
                status = "stale"
            row["data"].update(details)
            row["data"]["ended_at"] = time.time()
            if "started_monotonic" in row["data"]:
                row["data"]["execution_s"] = time.monotonic() - row["data"]["started_monotonic"]
            self._save(db, row, status)
            # The old attempt may finish, but can never rewrite the task's current_attempt.
            db.execute("UPDATE attempts SET status=? WHERE job_id=?", (status, job_id))
            db.execute("UPDATE outbox SET status='acked',acked=? WHERE job_id=? AND kind IN ('launch','cancel')",
                       (time.time(), job_id))
            self.event(db, "job." + status, job_id, details)

    @staticmethod
    def _stop_owned(child: subprocess.Popen[Any], expected: dict[str, Any], grace_s: float = 3) -> None:
        if child.poll() is not None:
            return
        if not alive(expected) or expected["pgid"] != expected["pid"]:
            raise RuntimeErrorCode("owner_identity_mismatch", "Refusing to signal a non-owned process group")
        def members() -> dict[int, dict[str, Any]]:
            found = {}
            for path in pathlib.Path("/proc").iterdir():
                if not path.name.isdigit():
                    continue
                try:
                    record = owner(int(path.name))
                    if (record["pgid"] == expected["pid"] and record["sid"] == expected["pid"]
                            and record["boot_id"] == expected["boot_id"] and record["state"] != "Z"):
                        found[record["pid"]] = record
                except (OSError, ValueError, KeyError):
                    continue
            return found
        known = members()
        os.killpg(expected["pid"], signal.SIGTERM)
        deadline = time.monotonic() + grace_s
        while time.monotonic() < deadline:
            living = {pid: record for pid, record in known.items() if alive(record)}
            if not living:
                break
            # A still-live original member pins this process group/session.
            known.update(members())
            time.sleep(0.05)
        for record in known.values():
            if not alive(record):
                continue
            # pidfd prevents PID reuse between the identity check and signal.
            pidfd = os.pidfd_open(record["pid"])
            try:
                if alive(record):
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
            finally:
                os.close(pidfd)
        child.wait()
        deadline = time.monotonic() + 2
        while any(alive(record) for record in known.values()):
            if time.monotonic() >= deadline:
                raise RuntimeErrorCode("owned_children_did_not_stop")
            time.sleep(0.02)

    def run(self, job_id: str) -> None:
        directory = self.root / "jobs" / safe_name(job_id, "job")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        held: list[tuple[str, int]] = []
        external: dict[str, dict[str, Any]] = {}
        with open(directory / "runner.lock", "a+") as runner_lock:
            try:
                fcntl.flock(runner_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            with self.transaction() as db:
                row = self._get(db, job_id)
                if row["status"] not in {"queued", "launching"}:
                    return
                spec = row["spec"]
                if not self._current(db, spec) or not self._attempt_current(db, spec):
                    self._save(db, row, "stale")
                    db.execute("UPDATE attempts SET status='stale' WHERE job_id=?", (job_id,))
                    db.execute("UPDATE outbox SET status='acked',acked=? WHERE id=?",
                               (time.time(), "launch:" + job_id))
                    self.event(db, "job.stale", job_id, {"phase": "before_resource_acquisition"})
                    return
                row["data"].update({"runner": owner(), "waiting_at": time.time()})
                self._save(db, row, "waiting_resources")
                db.execute("UPDATE outbox SET status='acked',acked=? WHERE id=?", (time.time(), "launch:" + job_id))
                self.event(db, "job.waiting_resources", job_id, {"runner": row["data"]["runner"], "resources": spec["resources"]})
            child = None
            try:
                held, external = self._acquire(job_id, spec)
                with self.transaction() as db:
                    row = self._get(db, job_id)
                    if not self._current(db, spec):
                        raise RuntimeErrorCode("stale_revision")
                    if not self._attempt_current(db, spec):
                        raise RuntimeErrorCode("stale_attempt")
                    candidate = None
                    if spec.get("candidate_id"):
                        candidate = db.execute("SELECT manifest FROM candidates WHERE id=? AND revision=?",
                                               (spec["candidate_id"], spec["revision"])).fetchone()
                # Verify immutable inputs immediately before launching the external operation.
                if candidate:
                    for artifact in json.loads(candidate["manifest"]).get("artifacts", []):
                        if digest(artifact["path"]) != artifact["sha256"]:
                            raise RuntimeErrorCode("artifact_hash_mismatch", artifact["path"])
                if self._cancelled(job_id):
                    raise RuntimeErrorCode("cancelled_while_queued")
                nonce = secrets.token_hex(32)
                claims = {name: {"fd": fd, "dev": os.fstat(fd).st_dev, "ino": os.fstat(fd).st_ino}
                          for name, fd in held}
                env = {k: v for k, v in os.environ.items() if inherited(k, spec.get("env_inherit"))}
                temporary = directory / "tmp"
                temporary.mkdir(exist_ok=True)
                env["TMPDIR"] = str(temporary)
                env["TMP"] = str(temporary)
                env["TEMP"] = str(temporary)
                env.update(spec["env"])
                for lease in external.values():
                    env.update(lease["env"])  # e.g. CUDA_VISIBLE_DEVICES of the GPU the pool leased
                env.update({"NPU_RUNTIME_ROOT": str(self.root), "NPU_RUNTIME_JOB_ID": job_id,
                            "NPU_RUNTIME_LEASE_NONCE": nonce, "NPU_RUNTIME_LEASES": encoded(claims)})
                atomic_json(directory / "execution.json", {"argv": spec["argv"], "cwd": spec["cwd"],
                            "cpu_affinity": spec.get("cpu_affinity"), "claims": claims})
                with open(directory / "output.log", "ab", buffering=0) as output:
                    child = subprocess.Popen([sys.executable, str(pathlib.Path(__file__).with_name("entry.py")),
                                              "--root", str(self.root), "_exec", job_id],
                                             cwd=spec["cwd"], env=env, stdin=subprocess.DEVNULL,
                                             stdout=output, stderr=subprocess.STDOUT,
                                             start_new_session=True, close_fds=True,
                                             pass_fds=tuple(fd for _, fd in held))
                    child_owner = owner(child.pid)
                    atomic_json(directory / "child-owner.json", child_owner)
                    with self.transaction() as db:
                        row = self._get(db, job_id)
                        started = time.time()
                        row["data"].update({"child": child_owner, "started_at": started,
                                           "started_monotonic": time.monotonic(),
                                           "queue_wait_s": started - row["created"],
                                           "lease_nonce_sha": hashlib.sha256(nonce.encode()).hexdigest(),
                                           "leases": claims,
                                           **({"external_leases": external} if external else {})})
                        self._save(db, row, "running")
                        db.execute("UPDATE attempts SET status='running' WHERE job_id=?", (job_id,))
                        self.event(db, "job.started", job_id, {"child": child_owner,
                                   "queue_wait_s": row["data"]["queue_wait_s"], "resources": spec["resources"],
                                   **({"external_leases": {n: v["lease_id"] for n, v in external.items()}}
                                      if external else {})})
                    # The child waits on this durable launch barrier before exec.
                    atomic_json(directory / "go.json", {"spec_sha": row["spec_sha"], "child": child_owner})
                    deadline = time.monotonic() + spec["timeout_s"]
                    outcome = "succeeded"
                    hooks = self.config.get("lease_hooks") or {}
                    renewed = {name: time.monotonic() for name in external}
                    while child.poll() is None:
                        for name, lease in external.items():
                            every = hooks.get(name, {}).get("renew_every_s")
                            if every and time.monotonic() - renewed[name] >= every:
                                self._after_hook(job_id, name, lease, "renew")
                                renewed[name] = time.monotonic()
                        if self._cancelled(job_id):
                            outcome = "cancelled"
                            self._stop_owned(child, child_owner)
                            break
                        if time.monotonic() >= deadline:
                            outcome = "timed_out"
                            self._stop_owned(child, child_owner)
                            break
                        time.sleep(0.15)
                    code = child.wait()
                    if code != 0 and outcome == "succeeded":
                        # Cancellation can reach the bootstrap before exec. In
                        # that case it exits between supervisor polls; bind its
                        # durable abort to this spec and process before calling
                        # the terminal state cancelled rather than failed.
                        aborted = read_json(directory / "exec-aborted.json", {})
                        cancelled_before_exec = (
                            aborted.get("reason") == "cancelled_before_exec"
                            and aborted.get("spec_sha") == row["spec_sha"]
                            and all(aborted.get("child", {}).get(k) == child_owner[k]
                                    for k in ("pid", "starttime", "boot_id"))
                            and self._cancelled(job_id))
                        outcome = "cancelled" if cancelled_before_exec else "failed"
                    output.flush()
                    os.fsync(output.fileno())
                    self._finish(job_id, outcome, {"exit_code": code})
            except BaseException as error:  # oak-fallback: job-terminal-record
                # Never clean up an arbitrary PID, only our still-owned child.
                cleanup_error = None
                if child is not None and child.poll() is None:
                    try:
                        self._stop_owned(child, child_owner)
                    except BaseException as stopping:  # oak-fallback: cleanup-error-recorded
                        cleanup_error = str(stopping)
                code = error.code if isinstance(error, RuntimeErrorCode) else type(error).__name__
                outcome = ("cancelled" if code == "cancelled_while_queued"
                           else "stale" if code in {"stale_revision", "stale_attempt"}
                           else "timed_out" if code == "resource_wait_timeout" else "failed")
                self._finish(job_id, outcome, {"error_code": code, "error": str(error), "cleanup_error": cleanup_error})
            finally:
                if external:
                    # Give the external leases back before the lock files, and only once our child is gone.
                    if child is None or child.poll() is not None:
                        self._release_all(job_id, external, "runner")
                    else:
                        with self.transaction() as db:
                            self.event(db, "lease.kept", job_id, {"reason": "the job's process is still alive",
                                                                  "leases": {n: v["lease_id"] for n, v in external.items()}})
                for _, fd in held:
                    os.close(fd)


def execute(root: str, job_id: str) -> None:
    """Child bootstrap: ownership is durable before any user program is executed."""
    runtime = Kernel(root)
    directory = runtime.root / "jobs" / safe_name(job_id, "job")
    actual = owner()
    atomic_json(directory / "child-owner.json", actual)
    deadline = time.monotonic() + 60
    while not (directory / "go.json").exists():
        if time.monotonic() >= deadline:
            raise RuntimeErrorCode("launch_barrier_timeout")
        time.sleep(0.02)
    go = read_json(directory / "go.json")
    if any(go["child"][k] != actual[k] for k in ("pid", "starttime", "boot_id")):
        raise RuntimeErrorCode("stale_launch_barrier")
    row = runtime.status(job_id)
    if (row["status"] != "running" or row["spec_sha"] != go["spec_sha"] or not row["current_revision"]
            or row["current_attempt"] != row["spec"]["attempt_id"]):
        raise RuntimeErrorCode("stale_launch_authorization")
    if row["data"].get("cancel_requested"):
        atomic_json(directory / "exec-aborted.json", {
            "reason": "cancelled_before_exec", "spec_sha": row["spec_sha"], "child": actual})
        raise RuntimeErrorCode("cancelled_before_exec")
    affinity = row["spec"].get("cpu_affinity")
    if affinity is not None:
        os.sched_setaffinity(0, affinity)
    for claim in row["data"]["leases"].values():
        os.set_inheritable(claim["fd"], True)
    os.chdir(row["spec"]["cwd"])
    os.execvpe(row["spec"]["argv"][0], row["spec"]["argv"], os.environ)


def verified_inherited_leases(root: str | None = None, job_id: str | None = None,
                              required: tuple[str, ...] = ()) -> dict[str, int]:
    """Validate a cooperative lock capability, never trust a boolean environment flag.

    The actual inherited FD, inode, unpredictable nonce, active job and live owner
    must agree. This is not protection against malicious code with the same UID.
    """
    root = root or os.environ.get("NPU_RUNTIME_ROOT")
    job_id = job_id or os.environ.get("NPU_RUNTIME_JOB_ID")
    nonce = os.environ.get("NPU_RUNTIME_LEASE_NONCE", "")
    if not root or not job_id or not nonce:
        raise RuntimeErrorCode("missing_lease_capability")
    runtime = _lease_kernel(root)
    row = runtime.status(job_id)
    if (row["status"] != "running" or not row["runner_alive"] or not row["current_revision"]
            or row["current_attempt"] != row["spec"]["attempt_id"]):
        raise RuntimeErrorCode("inactive_lease")
    if hashlib.sha256(nonce.encode()).hexdigest() != row["data"].get("lease_nonce_sha"):
        raise RuntimeErrorCode("invalid_lease_nonce")
    claims = json.loads(os.environ.get("NPU_RUNTIME_LEASES", "{}"))
    if claims != row["data"].get("leases"):
        raise RuntimeErrorCode("lease_claim_mismatch")
    result = {}
    for name, claim in claims.items():
        stat = os.fstat(claim["fd"])
        path_stat = os.stat(runtime.config["resources"][name])
        if (stat.st_dev, stat.st_ino) != (claim["dev"], claim["ino"]) or (
                stat.st_dev, stat.st_ino) != (path_stat.st_dev, path_stat.st_ino):
            raise RuntimeErrorCode("lease_fd_identity_mismatch")
        result[name] = claim["fd"]
    if any(name not in result for name in required):
        raise RuntimeErrorCode("missing_required_lease", ",".join(required))
    return result


def child_process_options(required: tuple[str, ...] = ()) -> dict[str, Any]:
    """Pass the verified lease through another cooperating Python subprocess."""
    claims = verified_inherited_leases(required=required)
    return {"pass_fds": tuple(claims.values()), "env": dict(os.environ)}
