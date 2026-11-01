"""Product CLI; execution is Linux-only, inspection utilities are portable."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from . import __version__


def read(path):
    return json.loads(Path(path).read_text())


def main():
    from .runtime.kernel import RuntimeErrorCode
    if sys.argv[1:2] == ["jobs"]:
        from .runtime.cli import main as runtime_main
        sys.argv.pop(1)
        return runtime_main()
    parser = argparse.ArgumentParser(prog="oak-forge")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    project = commands.add_parser("init", help="create a model-independent Agent team project")
    project.add_argument("directory")
    commands.add_parser("doctor", help="inspect local execution prerequisites without network/device access")
    plan = commands.add_parser("plan", help="freeze workflow, input and Skill hashes")
    plan.add_argument("manifest")
    plan.add_argument("--workspace", required=True)
    for command in ("run", "demo"):
        run = commands.add_parser(command)
        run.add_argument("--workspace", required=True)
        run.add_argument("--detach", action="store_true")
        run.add_argument("--timeout", type=float, default=86400)
        run.add_argument("--model", help="optional explicit OpenAI-compatible router model")
        run.add_argument("--base-url", default="https://api.deepseek.com")
    status = commands.add_parser("status")
    status.add_argument("--workspace", required=True)
    skill = commands.add_parser("skills")
    skill.add_argument("roots", nargs="*")
    context = commands.add_parser("context", help="emit a worker handoff with pinned Skill paths")
    context.add_argument("--workspace", required=True)
    context.add_argument("--stage", required=True)
    context.add_argument("--output", help="write a frozen JSON Worker handoff")
    accept = commands.add_parser("accept")
    accept.add_argument("--contract", required=True)
    accept.add_argument("--measurements", required=True)
    accept.add_argument("--output")
    probe = commands.add_parser("probe")
    probe.add_argument("--adb", required=True)
    probe.add_argument("--serial", required=True)
    probe.add_argument("--output", required=True)
    artifact = commands.add_parser("archive")
    artifact.add_argument("--root", required=True)
    artifact.add_argument("--source", required=True)
    artifact.add_argument("--lineage", required=True)
    artifact.add_argument("--producer", required=True, help="JSON producer receipt file")
    args = parser.parse_args()
    try:
        if args.command == "init":
            from .project import initialize
            result = initialize(args.directory)
        elif args.command == "doctor":
            from .doctor import inspect
            result = inspect()
        elif args.command == "skills":
            from .skills import inventory
            result = inventory(args.roots or [str(Path(__file__).parent / "data/skills")])
        elif args.command == "accept":
            from .acceptance import check
            result = check(read(args.contract), read(args.measurements))
            if args.output:
                from .runtime.kernel import atomic_json
                atomic_json(Path(args.output).resolve(), result)
        elif args.command == "archive":
            from .artifacts import ArtifactStore
            result = ArtifactStore(args.root).put(args.source, args.lineage, read(args.producer))
        elif args.command == "probe":
            from .platform import probe
            result = probe(args.adb, args.serial, args.output)
        else:
            from .workflow import Workflow
            workspace = Path(args.workspace).resolve()
            if args.command == "plan":
                workflow = Workflow.create(args.manifest, workspace)
                result = {"frozen": True, "workspace": str(workspace), "sha256": workflow.plan_sha}
            elif args.command == "context":
                workflow = Workflow(workspace)
                result = workflow.context(args.stage)
                if args.output:
                    from .runtime.kernel import atomic_json
                    target = Path(args.output).resolve()
                    if target.exists():
                        raise ValueError("handoff output exists; choose a new filename")
                    atomic_json(target, result)
            elif args.command == "status":
                result = Workflow(workspace).snapshot()
            else:
                if sys.platform != "linux":
                    raise ValueError("execution requires Linux; use plan/context/skills/accept on macOS")
                if args.command == "demo" and not (workspace / "workflow.json").exists():
                    template = Path(__file__).parent / "data" / "demo.json"
                    Workflow.create(template, workspace)
                if args.detach:
                    # Validate before spawning; running jobs and coordinator have
                    # no terminal/pipe tied to the caller. Secrets stay in env.
                    Workflow(workspace)
                    command = [sys.executable, "-m", "oak_forge", "run", "--workspace", str(workspace),
                               "--timeout", str(args.timeout)]
                    if args.model:
                        command += ["--model", args.model, "--base-url", args.base_url]
                    with (workspace / "coordinator.log").open("ab", buffering=0) as output:
                        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                                                stderr=output, start_new_session=True, close_fds=True)
                    result = {"coordinator_started": True, "pid": proc.pid, "workspace": str(workspace),
                              "note": "Start receipt; use status to inspect completion."}
                else:
                    from .router import Router
                    router = Router(args.model, args.base_url) if args.model else None
                    result = Workflow(workspace).run(router=router, timeout_s=args.timeout)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        if isinstance(result, dict) and (result.get("accepted") is False or result.get("status") == "needs_review"):
            raise SystemExit(1)
    except (ValueError, OSError, KeyError, StopIteration, RuntimeErrorCode) as error:
        print(json.dumps({"error": type(error).__name__, "detail": str(error)}), file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
