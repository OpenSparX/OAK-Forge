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


def context_options(parser):
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--brief", action="store_true", default=None, help="emit goal, gaps and evidence references")
    view.add_argument("--full", dest="brief", action="store_false", help="include full frozen context")


def main():
    from .runtime.kernel import RuntimeErrorCode
    if sys.argv[1:2] == ["jobs"]:
        from .runtime.cli import main as runtime_main
        sys.argv.pop(1)
        return runtime_main()
    parser = argparse.ArgumentParser(prog="oak-forge")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    project = commands.add_parser("init", help="create an inference Infra task project")
    project.add_argument("directory")
    project.add_argument("--kind", choices=["inference_acceleration", "operator_development", "compiler_deployment"], default="inference_acceleration")
    project.add_argument("--fixture", action="store_true", help="CPU-only domain protocol fixture")
    project.add_argument("--template", choices=["cpu-fixture"], help="explicit legacy v0.2 five-role fixture")
    domain = commands.add_parser("infra", help="domain planning and bounded optimization campaigns")
    operations = domain.add_subparsers(dest="operation", required=True)
    domain_plan = operations.add_parser("plan")
    domain_plan.add_argument("--project", required=True)
    start = operations.add_parser("start")
    start.add_argument("--project", required=True)
    start.add_argument("--campaign", required=True)
    for operation in ["run", "status", "context", "digest", "resume", "note", "propose", "retry-stage", "resolve"]:
        op = operations.add_parser(operation)
        op.add_argument("--campaign", required=True)
        if operation == "resume":
            op.add_argument("--max-chars", type=int, default=6000, help="size bound of the brief; lists give way, state does not")
        if operation == "note":
            op.add_argument("--kind", required=True, choices=["decision", "assumption", "finding", "question"])
            op.add_argument("--text", required=True, help="at most 400 characters")
            op.add_argument("--candidate", help="the registered proposal this note is about")
            op.add_argument("--resolves", type=int, nargs="*", default=[], help="open notes this one answers or replaces")
            op.add_argument("--actor", help="defaults to the current OS user")
        if operation == "propose":
            op.add_argument("--file", required=True)
        if operation == "retry-stage":
            op.add_argument("--stage", help="defaults to the stage that stopped the campaign")
        if operation == "resolve":
            op.add_argument("--action", choices=["abandon-candidate"], required=True)
        if operation in ("retry-stage", "resolve"):
            op.add_argument("--reason", required=True, help="recorded in the campaign audit log")
            op.add_argument("--actor", help="defaults to the current OS user")
        if operation == "context":
            context_options(op)
        if operation == "status":
            op.add_argument("--since", help="poll with the previous decision cursor; use an empty cursor to start")
        if operation == "run":
            op.add_argument("--timeout", type=float, default=86400)
            op.add_argument("--detach", action="store_true")
            op.add_argument("--model", help="optional model that picks among eligible hypotheses; sees public results only")
            op.add_argument("--base-url", default="https://api.deepseek.com")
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
    status.add_argument("--since", help="poll with the previous decision cursor; use an empty cursor to start")
    retry = commands.add_parser("retry", help="give a finished stage and its dependents a fresh attempt")
    retry.add_argument("--workspace", required=True)
    retry.add_argument("--stage", required=True)
    retry.add_argument("--reason", required=True, help="recorded in the workspace attempt log")
    retry.add_argument("--actor", default="operator")
    skill = commands.add_parser("skills")
    skill.add_argument("roots", nargs="*")
    context = commands.add_parser("context", help="emit a worker handoff with pinned Skill paths")
    context.add_argument("--workspace", required=True)
    context.add_argument("--stage", required=True)
    context.add_argument("--output", help="write a frozen JSON Worker handoff")
    context.add_argument("--allow-drift", action="store_true",
                         help="inspect history: report changed frozen inputs in the handoff instead of failing")
    context_options(context)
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
            if args.template:
                from .project import initialize
                result = initialize(args.directory)
            else:
                from .infra import create_project
                result = create_project(args.directory, args.kind, args.fixture)
        elif args.command == "infra":
            from .campaign import Campaign
            if args.operation == "plan":
                from .infra import planning_report
                result = planning_report(args.project)
            elif args.operation == "start":
                result = Campaign.create(args.project, args.campaign).snapshot()
            else:
                campaign = Campaign(args.campaign)
                if args.operation == "status":
                    result = campaign.snapshot()
                elif args.operation == "context":
                    result = campaign.context(brief=args.brief)
                elif args.operation == "digest":
                    result = campaign.digest()
                elif args.operation == "resume":
                    result = campaign.resume(args.max_chars)
                elif args.operation == "note":
                    result = campaign.note(args.kind, args.text, candidate=args.candidate, resolves=args.resolves,
                                           actor=args.actor)
                elif args.operation == "propose":
                    result = campaign.propose(read(args.file))
                elif args.operation == "retry-stage":
                    result = campaign.retry_stage(args.stage, reason=args.reason, actor=args.actor)
                elif args.operation == "resolve":
                    result = campaign.resolve(args.action, reason=args.reason, actor=args.actor)
                elif args.detach:
                    if sys.platform != "linux":
                        raise ValueError("campaign execution requires Linux")
                    campaign.verify()
                    command = [sys.executable, "-m", "oak_forge", "infra", "run", "--campaign", str(campaign.root),
                               "--timeout", str(args.timeout)]
                    if args.model:
                        command += ["--model", args.model, "--base-url", args.base_url]
                    with (campaign.root / "coordinator.log").open("ab", buffering=0) as output:
                        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                                start_new_session=True, close_fds=True)
                    result = {"coordinator_started": True, "pid": proc.pid, "campaign": str(campaign.root)}
                else:
                    from .router import Router
                    router = Router(args.model, args.base_url) if args.model else None
                    result = campaign.run(timeout_s=args.timeout, router=router)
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
                result = workflow.context(args.stage, brief=args.brief, strict=not args.allow_drift)
                if args.output:
                    from .runtime.kernel import atomic_json
                    target = Path(args.output).resolve()
                    if target.exists():
                        raise ValueError("handoff output exists; choose a new filename")
                    atomic_json(target, result)
            elif args.command == "status":
                result = Workflow(workspace).snapshot()
            elif args.command == "retry":
                workflow = Workflow(workspace)
                try:
                    result = workflow.retry(args.stage, reason=args.reason, actor=args.actor)
                finally:
                    if workflow.kernel is not None:
                        workflow.kernel.close()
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
        since = getattr(args, "since", None)
        if since is not None:
            from .goal import observe
            result = observe(result, since)
            if args.command == "infra" and result["wake"]:
                # Woken after a long quiet stretch, the caller may no longer hold what led here.
                result["resume"] = "oak-forge infra resume --campaign " + str(Path(args.campaign).resolve())
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        if since is None and isinstance(result, dict) and (result.get("accepted") is False or result.get("status") == "needs_review"):
            raise SystemExit(1)
    except (ValueError, OSError, KeyError, StopIteration, RuntimeErrorCode) as error:
        print(json.dumps({"error": type(error).__name__, "detail": str(error)}), file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
