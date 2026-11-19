"""Worker integration: verified job context, messages and durable tool receipts."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import time
import uuid

from .runtime.kernel import (Kernel, atomic_json, digest, safe_name, sha,
                             verified_inherited_leases, child_process_options)


class CommandFailed(RuntimeError):
    def __init__(self, receipt: dict):
        self.receipt = receipt
        super().__init__("command failed; inspect " + receipt["receipt_path"])


class WorkerContext:
    """Access a running registered job. This is not an OS permission sandbox."""
    def __init__(self, kernel: Kernel, job_id: str):
        self.kernel, self.job_id = kernel, job_id
        self.job = kernel.status(job_id)
        self.workspace = kernel.root.parent
        self.stage_id = self.job["spec"].get("stage_id", "default")

    @classmethod
    def from_environment(cls):
        root, job_id = os.environ.get("NPU_RUNTIME_ROOT"), os.environ.get("NPU_RUNTIME_JOB_ID")
        if not root or not job_id:
            raise ValueError("Worker must run as a registered OAK-Forge job")
        verified_inherited_leases(root, job_id)
        return cls(Kernel(root), job_id)

    def observe(self, facts: dict):
        return self.kernel.message("observe", self.job_id, "worker-" + uuid.uuid4().hex, facts)

    def handoff(self, *, brief=False):
        """Read verified phase context, selected Skills and frozen Infra task."""
        from .workflow import Workflow
        return Workflow(self.workspace).context(self.stage_id, brief=brief)

    def _notes(self):
        from .workflow import Workflow
        infra = Workflow(self.workspace).plan.get("infra") or {}
        if "notes_file" not in infra:
            raise ValueError("notes belong to an Infra campaign")
        return infra

    def notes(self):
        """Open campaign notes for this candidate, newest first, exactly as they were written."""
        from . import journal
        infra = self._notes()
        return journal.relevant(infra["notes_file"], (infra.get("hypothesis") or {}).get("id"))

    def note(self, kind: str, text: str, *, resolves=()):
        """Record a decision, assumption, finding or question so a later attempt or session gets it back."""
        from . import discipline, journal
        from .infra import known_terms
        infra = self._notes()
        config, proposal = infra["task"].get("discipline"), infra.get("hypothesis")
        check = None
        if isinstance(config, dict) and "glossary" in config:
            check = lambda value: discipline.undefined_terms(value, config["glossary"], known_terms(infra["task"], proposal))
        return journal.add(infra["notes_file"], kind, text, actor="worker:" + self.stage_id,
                           candidate=(proposal or {}).get("id"), resolves=resolves, undefined=check)

    def pending_steering(self):
        return [{"message_id": row["id"].removeprefix("message:"),
                 "payload": row["payload"]["payload"]}
                for row in self.kernel.pending_steering(self.job_id)]

    def acknowledge(self, message_ids: list[str]):
        self.kernel.acknowledge_steering(self.job_id, message_ids)

    def output(self, output_id: str, value: dict):
        plan = json.loads((self.workspace / "workflow.json").read_text())
        stage = next(s for s in plan["stages"] if s["id"] == self.stage_id)
        entry = next(o for o in stage.get("outputs", []) if o["id"] == output_id)
        path = Path(entry["path"]).resolve()
        if not path.is_relative_to(self.workspace):
            raise ValueError("Worker output outside workspace")
        atomic_json(path, value)
        return str(path)

    def command(self, command_id: str, argv: list[str], *, reuse_success=False) -> dict:
        """Run one foreground tool in the job's process group and lease scope.

        The job timeout/cancel controls the whole group; no second detached
        supervisor is created. Existing uncertain/failed commands never replay.
        """
        safe_name(command_id, "command")
        if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or "\0" in a for a in argv):
            raise ValueError("command argv array required")
        directory = self.kernel.root / "jobs" / self.job_id / "commands" / command_id
        request = {"job_id": self.job_id, "argv": argv, "cwd": self.job["spec"]["cwd"]}
        request_sha = sha(request)
        receipt_path = directory / "receipt.json"
        if directory.exists():
            old_request = json.loads((directory / "request.json").read_text())
            if sha(old_request) != request_sha:
                raise ValueError("command identity conflict; use a new command id")
            if not receipt_path.exists():
                raise ValueError("command outcome uncertain; inspect original evidence before recovery")
            receipt = json.loads(receipt_path.read_text())
            if receipt.get("request_sha256") != request_sha:
                raise ValueError("command receipt identity mismatch")
            for item in receipt["streams"].values():
                if digest(item["path"]) != item["sha256"]:
                    raise ValueError("command evidence drift")
            if receipt["returncode"] != 0:
                raise CommandFailed(receipt)
            if not reuse_success:
                raise ValueError("command already completed; explicitly reuse its receipt or use a new command id")
            return receipt
        directory.mkdir(parents=True, exist_ok=False)
        atomic_json(directory / "request.json", request)
        code, error_type = None, None
        started = time.monotonic()
        with (directory / "stdout.log").open("xb") as stdout, (directory / "stderr.log").open("xb") as stderr:
            try:
                # Inherit verified lease FDs, keep the job's process group, and
                # let the existing supervisor own timeout/cancel behavior.
                proc = subprocess.Popen(argv, cwd=request["cwd"], stdin=subprocess.DEVNULL,
                                        stdout=stdout, stderr=stderr,
                                        **child_process_options())
                code = proc.wait()
            except OSError as exc:
                error_type = type(exc).__name__
                stderr.write((str(exc) + "\n").encode())
            finally:
                for stream in (stdout, stderr):
                    stream.flush()
                    os.fsync(stream.fileno())
        receipt = {"job_id": self.job_id, "command_id": command_id,
                   "request_sha256": request_sha, "returncode": code,
                   "error_type": error_type, "elapsed_s": time.monotonic() - started,
                   "receipt_path": str(receipt_path), "streams": {}}
        for name in ("stdout", "stderr"):
            path = directory / (name + ".log")
            receipt["streams"][name] = {"path": str(path), "sha256": digest(path), "bytes": path.stat().st_size}
        atomic_json(receipt_path, receipt)
        self.observe({"command_id": command_id, "returncode": code, "receipt": str(receipt_path)})
        if code != 0:
            raise CommandFailed(receipt)
        return receipt
