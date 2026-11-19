"""Exercise installed product commands as a new colleague, CPU only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import shutil
from contextlib import contextmanager


@contextmanager
def validation_directory():
    root = Path(tempfile.mkdtemp(prefix="forge-onboarding-"))
    try:
        yield str(root)
    except BaseException:
        # Detached supervisors may still be running after an assertion or CLI
        # timeout. Preserve their entire workspace instead of deleting evidence.
        print("onboarding workspace retained: " + str(root), file=sys.stderr)
        raise
    else:
        shutil.rmtree(root)


def main():
    if sys.platform != "linux":
        raise SystemExit("onboarding execution requires Linux")
    prefix = [sys.executable, "-m", "oak_forge"]
    def command(*argv, expected=0):
        proc = subprocess.run(prefix + list(argv), capture_output=True, text=True, timeout=300)
        if proc.returncode != expected:
            raise AssertionError({"argv": argv, "returncode": proc.returncode,
                                  "stdout": proc.stdout, "stderr": proc.stderr})
        return json.loads(proc.stdout or proc.stderr)
    with validation_directory() as temporary:
        root = Path(temporary)
        project, workspace = root / "project with space", root / "run"
        assert command("doctor")["execution_ready"]
        assert len(command("skills")) == 6
        command("init", str(project), "--template", "cpu-fixture")
        command("plan", str(project / "workflow.json"), "--workspace", str(workspace))
        handoff = root / "handoff.json"
        command("context", "--workspace", str(workspace), "--stage", "engineer", "--output", str(handoff))
        assert json.loads(handoff.read_text())["stage"]["role"] == "engineer"
        assert command("run", "--workspace", str(workspace))["accepted"]
        before = command("jobs", "--root", str(workspace / "runtime"), "events")
        assert command("run", "--workspace", str(workspace))["accepted"]
        after = command("jobs", "--root", str(workspace / "runtime"), "events")
        assert sum(e["kind"] == "job.started" for e in before) == sum(e["kind"] == "job.started" for e in after) == 5
        assert not command("status", "--workspace", str(workspace))["coordinator"]["alive"]
        bad_project, bad_workspace = root / "bad-project", root / "bad-run"
        command("init", str(bad_project), "--template", "cpu-fixture")
        path = bad_project / "settings.json"
        settings = json.loads(path.read_text()); settings["method"] = "broken"
        path.write_text(json.dumps(settings))
        command("plan", str(bad_project / "workflow.json"), "--workspace", str(bad_workspace))
        result = command("run", "--workspace", str(bad_workspace), expected=1)
        assert result["accepted"] is False and result["stages"]["archive"] == "pending"
        # A terminal job receipt precedes supervisor process teardown. Wait for
        # owned identities to exit before removing temporary NAS directories.
        from oak_forge.runtime.kernel import Kernel, alive
        domain = root / "infra project"
        campaign = root / "campaign"
        command("init", str(domain), "--fixture", "--kind", "operator_development")
        assert command("infra", "plan", "--project", str(domain))["ready"]
        command("infra", "start", "--project", str(domain), "--campaign", str(campaign))
        assert command("infra", "run", "--campaign", str(campaign))["accepted_candidate"] == "repair-numerics"
        assert command("infra", "run", "--campaign", str(campaign))["accepted"]
        assert command("infra", "status", "--campaign", str(campaign))["budget"]["candidates_used"] == 2
        assert "skills" in command("infra", "context", "--campaign", str(campaign))
        real = root / "real"
        command("init", str(real))
        assert not command("infra", "plan", "--project", str(real))["ready"]
        command("infra", "start", "--project", str(real), "--campaign", str(root / "blocked"), expected=2)
        for workspace in (workspace, bad_workspace, campaign / "shared", *sorted((campaign / "candidates").iterdir())):
            kernel = Kernel(str(workspace / "runtime"))
            try:
                deadline = time.monotonic() + 15
                while any(alive(job["data"].get("runner")) or alive(job["data"].get("child"))
                          for job in kernel.status()):
                    if time.monotonic() >= deadline:
                        raise AssertionError("owned supervisor did not exit after terminal receipts")
                    time.sleep(.05)
            finally:
                kernel.close()
    print(json.dumps({"pass": True, "checks": ["installed_templates", "project_paths_with_spaces", "handoff_export",
        "five_role_acceptance", "resume_no_replay", "coordinator_identity", "bad_candidate_rejected", "archive_blocked",
        "domain_plan", "public_repair_loop", "domain_resume", "domain_handoff", "unconfigured_platform_blocked"],
        "scope": "CPU fixtures; no model, GPU, ADB or provider API"}))


if __name__ == "__main__":
    main()
