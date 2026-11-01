#!/usr/bin/env python3
"""Real Linux processes and filesystem fault tests, with no GPU/ADB access.

Use an experiment-owned NAS directory as --work-root; evidence remains there.
All resource locks are synthetic locks inside that directory.
"""
import argparse
import fcntl
import hashlib
import json
import os
import pathlib
import signal
import subprocess
import sys
import time
import traceback
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from oak_forge.runtime.kernel import Kernel, RuntimeErrorCode, alive, owner


def wait_for(check, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for condition")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--work-root", required=True)
    args = p.parse_args()
    root = pathlib.Path(args.work_root).resolve() / ("fault-" + uuid.uuid4().hex[:12])
    root.mkdir(parents=True)
    locks = root / "synthetic-locks"
    locks.mkdir()
    resources = {name: str(locks / (name + ".lock"))
                 for name in ("board", "gpu1", "adb_sync", "adb_control", "adb_transport")}
    runtime = Kernel.initialize(str(root / "state"), resources)
    results = []
    pythonpath = str(pathlib.Path(__file__).resolve().parents[1] / "src")
    env = {**os.environ, "PYTHONPATH": pythonpath}

    def spec(name, code, **kwargs):
        return {"job_id": name, "task_id": name, "argv": [sys.executable, "-c", code],
                "cwd": str(root), "env": {"PYTHONPATH": pythonpath}, **kwargs}

    def finished(name):
        def ready():
            row = runtime.status(name)
            return row if row["status"] in {"succeeded", "failed", "cancelled", "timed_out", "stale", "interrupted"} else None
        return wait_for(ready)

    def check(name, fn):
        started = time.time()
        try:
            evidence = fn()
            results.append({"name": name, "pass": True, "started": started,
                            "ended": time.time(), "evidence": evidence})
        except BaseException:
            results.append({"name": name, "pass": False, "started": started,
                            "ended": time.time(), "error": traceback.format_exc()})
            raise
        finally:
            (root / "fault-results.json").write_text(json.dumps({
                "test_scope": "Linux CPU-only synthetic jobs; no GPU/ADB", "root": str(root),
                "results": results}, indent=2))

    def duplicate():
        marker = root / "duplicate-count"
        item = spec("duplicate", f"import pathlib,time; p=pathlib.Path({str(marker)!r}); "
                    "p.open('a').write('one\\n'); time.sleep(0.4)")
        runtime.submit(item, launch=False)
        payload = root / "duplicate.json"
        payload.write_text(json.dumps(item))
        processes = [subprocess.Popen([sys.executable, "-m", "oak_forge.runtime", "--root", str(runtime.root),
                                      "submit", "--spec", str(payload)], env=env, stdout=subprocess.DEVNULL)
                     for _ in range(4)]
        assert all(proc.wait() == 0 for proc in processes)
        row = finished("duplicate")
        assert row["status"] == "succeeded", row
        assert marker.read_text().splitlines() == ["one"]
        assert len([x for x in runtime.events(job_id="duplicate") if x["kind"] == "job.started"]) == 1
        try:
            runtime.submit({**item, "argv": [sys.executable, "-c", "pass"]})
        except RuntimeErrorCode as error:
            assert error.code == "job_id_conflict"
        else:
            raise AssertionError("conflicting job_id accepted")
        return {"side_effect_count": 1, "controllers": 4, "spec_conflict_rejected": True}

    def disconnected():
        marker = root / "disconnected-done"
        release = root / "disconnected-release"
        code = (f"import pathlib,time; p=pathlib.Path({str(release)!r}); "
                "\nwhile not p.exists(): time.sleep(0.02)\n"
                f"pathlib.Path({str(marker)!r}).write_text('done')")
        item = spec("disconnected", code, timeout_s=60)
        script = ("import json,time; from oak_forge.runtime import Kernel; "
                  f"k=Kernel({str(runtime.root)!r}); k.submit(json.loads({json.dumps(item)!r})); "
                  "print('receipt',flush=True); time.sleep(60)")
        controller = subprocess.Popen([sys.executable, "-c", script], env=env, stdout=subprocess.PIPE, text=True)
        try:
            assert controller.stdout.readline().strip() == "receipt"
            os.kill(controller.pid, signal.SIGKILL)
            controller.wait()
            release.write_text("release only after controller was killed")
            recovered = Kernel(str(runtime.root))
            recovered.reconcile()
            row = finished("disconnected")
            assert row["status"] == "succeeded", row
            assert marker.read_text() == "done"
            assert len([x for x in runtime.events(job_id="disconnected") if x["kind"] == "job.started"]) == 1
            return {"controller_exit": controller.returncode, "job_survived": True, "executions": 1}
        finally:
            release.write_text("release")
            if controller.poll() is None:
                controller.kill()
                controller.wait()
            controller.stdout.close()

    def cancellation():
        unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], start_new_session=True)
        try:
            foreign_owner = owner(unrelated.pid)
            altered = {**foreign_owner, "starttime": foreign_owner["starttime"] + 1}
            try:
                Kernel._stop_owned(unrelated, altered)
            except RuntimeErrorCode as error:
                assert error.code == "owner_identity_mismatch"
            else:
                raise AssertionError("mismatched owner was signalled")
            runtime.submit(spec("cancel-owned", "import time; time.sleep(20)"))
            wait_for(lambda: runtime.status("cancel-owned")["status"] == "running")
            runtime.cancel("cancel-owned", "cancel-owned-message", "fault-test")
            row = finished("cancel-owned")
            assert row["status"] == "cancelled", row
            assert not alive(row["data"]["child"])
            assert unrelated.poll() is None
            return {"cancelled_owned_child": True, "unrelated_alive": True,
                    "pid_starttime_guard_rejected": True}
        finally:
            if unrelated.poll() is None:
                unrelated.terminate()
                unrelated.wait()

    def revisions():
        artifact = root / "candidate-input"
        artifact.write_text("fixed")
        manifest = {"artifacts": [{"path": str(artifact),
                                 "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}]}
        runtime.register_candidate("candidate", "revision-task", 1, manifest)
        release = root / "revision-release"
        old_code = (f"import pathlib,time; p=pathlib.Path({str(release)!r}); "
                    "\nwhile not p.exists(): time.sleep(0.02)\n")
        runtime.submit(spec("old-attempt", old_code,
                            task_id="revision-task", candidate_id="candidate", revision=1))
        wait_for(lambda: runtime.status("old-attempt")["status"] == "running")
        runtime.register_candidate("candidate", "revision-task", 2, {**manifest, "label": "new"})
        runtime.submit(spec("new-attempt", "pass", task_id="revision-task",
                            candidate_id="candidate", revision=2))
        assert finished("new-attempt")["status"] == "succeeded"
        release.write_text("release")
        row = finished("old-attempt")
        assert row["status"] == "stale", row
        assert row["current_attempt"] == "new-attempt"
        try:
            runtime.artifact("old-attempt", "stale-artifact", str(artifact))
        except RuntimeErrorCode as error:
            assert error.code == "stale_revision"
        else:
            raise AssertionError("stale publication accepted")
        try:
            runtime.submit(spec("old-revision", "pass", task_id="revision-task",
                                candidate_id="candidate", revision=1))
        except RuntimeErrorCode as error:
            assert error.code == "stale_revision"
        else:
            raise AssertionError("stale submit accepted")
        return {"old_result": "stale", "current_attempt": "new-attempt", "stale_publish_refused": True}

    def event_durability():
        runtime.submit(spec("event-job", "pass"), launch=False)
        receipt = runtime.message("observe", "event-job", "durable-observation", {"fact": "confirmed"})
        recovered = Kernel(str(runtime.root))
        events = recovered.events()
        assert any(x["seq"] == receipt["event_seq"] for x in events)
        crash = ("import os; from oak_forge.runtime import Kernel; "
                 f"k=Kernel({str(runtime.root)!r}); "
                 "\nwith k.transaction() as db:\n k.event(db,'uncommitted',None,{}); os._exit(77)\n")
        proc = subprocess.run([sys.executable, "-c", crash], env=env)
        assert proc.returncode == 77
        events = Kernel(str(runtime.root)).events()
        assert not any(x["kind"] == "uncommitted" for x in events)
        assert any(x["seq"] == receipt["event_seq"] for x in events)
        runtime.launch("event-job")
        assert finished("event-job")["status"] == "succeeded"
        return {"confirmed_event_seq": receipt["event_seq"], "uncommitted_event_rolled_back": True,
                "journal_mode": "DELETE", "synchronous": "FULL"}

    def capabilities():
        code = ("import json,subprocess,sys,os; "
                "from oak_forge.runtime import verified_inherited_leases,child_process_options,RuntimeErrorCode; "
                "a=verified_inherited_leases(required=('board',)); "
                "subprocess.run([sys.executable,'-c',"
                "'from oak_forge.runtime import verified_inherited_leases; assert verified_inherited_leases(required=(\"board\",))'],"
                "check=True,**child_process_options(required=('board',))); "
                "os.environ['NPU_RUNTIME_LEASE_NONCE']='fake'; "
                "\ntry: verified_inherited_leases(required=('board',))\n"
                "except RuntimeErrorCode as e: assert e.code=='invalid_lease_nonce'\n"
                "else: raise AssertionError('fake accepted')\n"
                "print('capability-ok')")
        runtime.submit(spec("capability", code, resources=["board"]))
        row = finished("capability")
        assert row["status"] == "succeeded", (row, runtime.tail("capability"))
        assert "capability-ok" in runtime.tail("capability")["text"]
        return {"inherited_fd_grandchild": True, "fake_nonce_rejected": True}

    def queue_and_serial():
        marker = root / "adb-order"
        common = f"import pathlib,time; p=pathlib.Path({str(marker)!r}); "
        sync = spec("sync", common + "p.open('a').write('sync\\n'); time.sleep(0.1)",
                    resources=["board", "adb_sync"])
        control = spec("control", common + "p.open('a').write('control\\n'); time.sleep(0.2)",
                       resources=["board", "adb_control"])
        runtime.submit(sync, launch=False)
        runtime.submit(control, launch=False)
        runtime.launch("sync")
        wait_for(lambda: runtime.status("sync")["status"] == "waiting_resources")
        runtime.launch("control")
        assert finished("control")["status"] == "succeeded"
        row = finished("sync")
        assert row["status"] == "succeeded", row
        assert marker.read_text().splitlines() == ["control", "sync"]
        assert row["data"]["queue_wait_s"] > 0.15
        assert row["data"]["execution_s"] > 0
        return {"synthetic_adb_order": ["control", "sync"], "queue_wait_s": row["data"]["queue_wait_s"],
                "execution_s": row["data"]["execution_s"]}

    def orphan_no_replay():
        marker = root / "orphan-count"
        release = root / "orphan-release"
        code = (f"import pathlib,time; pathlib.Path({str(marker)!r}).open('a').write('once\\n'); "
                f"p=pathlib.Path({str(release)!r}); "
                "\nwhile not p.exists(): time.sleep(0.02)\n")
        runtime.submit(spec("orphan", code, timeout_s=60))
        try:
            row = wait_for(lambda: (r if (r := runtime.status("orphan"))["status"] == "running" else None))
            wait_for(lambda: marker.exists())
            original_runner = row["data"]["runner"]
            assert alive(original_runner)
            os.kill(original_runner["pid"], signal.SIGKILL)
            wait_for(lambda: not alive(original_runner))
            runtime.reconcile()
            row = runtime.status("orphan")
            assert row["status"] == "orphaned", row
            release.write_text("release")
            wait_for(lambda: not alive(row["data"]["child"]))
            runtime.reconcile()
            assert runtime.status("orphan")["status"] == "interrupted"
            assert marker.read_text().splitlines() == ["once"]
            return {"runner_killed": True, "child_observed_orphaned": True,
                    "result_unknown_not_replayed": True, "side_effect_count": 1}
        finally:
            release.write_text("release")

    check("duplicate_submit_and_spec_conflict", duplicate)
    check("controller_sigkill_reattach", disconnected)
    check("cancel_only_owned_identity", cancellation)
    check("revision_and_stale_attempt_fencing", revisions)
    check("acknowledged_events_and_uncommitted_crash", event_durability)
    check("inherited_real_lock_capability", capabilities)
    check("synthetic_adb_serial_and_control_priority", queue_and_serial)
    check("runner_crash_orphan_no_replay", orphan_no_replay)
    # Confirm all synthetic workers have ended and keep complete test evidence.
    wait_for(lambda: not any(alive(r["data"].get("runner")) or alive(r["data"].get("child")) for r in runtime.status()))
    report = {"status": "PASS", "tests": len(results), "root": str(root), "results": results,
              "scope": "Real Linux processes and requested filesystem; no destructive NFS/server outage simulated"}
    path = root / "fault-results.json"
    path.write_text(json.dumps(report, indent=2))
    print(json.dumps({"status": "PASS", "tests": len(results), "report": str(path)}))


if __name__ == "__main__":
    main()
