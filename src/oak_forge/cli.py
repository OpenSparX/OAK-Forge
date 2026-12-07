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


def pairs(items, usage):
    """Repeatable NAME=VALUE options as a dict; each name once, both sides non-empty."""
    named = {}
    for item in items:
        name, separator, value = item.partition("=")
        if not separator or not name or not value or name in named:
            raise ValueError(usage + ": " + item)
        named[name] = value
    return named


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
    domain_query = operations.add_parser("query", help="search indexed subtasks, notes, campaigns or Pareto leaderboard")
    domain_query.add_argument("--project", required=True)
    domain_query.add_argument("--campaign", action="append", default=[],
                              help="campaign directory to index/filter before querying; repeatable")
    domain_query.add_argument("--target", choices=["subtasks", "notes", "campaigns", "leaderboard"], default="subtasks")
    domain_query.add_argument("--kind", help="entry_kind (candidate/submission/exploration) or note kind")
    domain_query.add_argument("--status", help="filter by status")
    domain_query.add_argument("--failure", help="filter subtasks by failure category (e.g. E_NUMERICAL, E_NOT_PROMOTED)")
    domain_query.add_argument("--technique", help="filter subtasks by technique")
    domain_query.add_argument("--accepted", action="store_true", default=None, help="only accepted entries")
    domain_query.add_argument("--open-only", action="store_true", help="with --target notes: only open notes")
    domain_query.add_argument("--text", help="substring search over hypothesis/rationale/technique/param_diff/note text")
    domain_query.add_argument("--metric", help="with --target leaderboard: primary metric name")
    domain_query.add_argument("--direction", choices=["min", "max"], help="with --target leaderboard: sort direction")
    domain_query.add_argument("--pareto", action="append", default=[], metavar="METRIC:min|max",
                              help="with --target leaderboard: Pareto axis (repeatable, e.g. mean_kl:min --pareto bpw:min)")
    domain_query.add_argument("--include-stale", action="store_true",
                              help="with --target leaderboard: rank rows measured on inputs that changed with current ones")
    domain_query.add_argument("--limit", type=int, default=50)
    start = operations.add_parser("start")
    start.add_argument("--project", required=True)
    start.add_argument("--campaign", required=True)
    for operation in ["run", "status", "context", "digest", "resume", "note", "propose", "retry-stage", "resolve", "deliver",
                      "explore", "rebase", "submit", "hotfix", "replay"]:
        op = operations.add_parser(operation)
        op.add_argument("--campaign", required=True)
        if operation == "replay":
            op.add_argument("--rules", help="comma-separated replay rules (default: all built-in and plugin rules)")
            op.add_argument("--plugin", help="a Python file defining RULES = {name: function} with extra rules")
            op.add_argument("--phase", help="the promotion phase, when the task promotes in more than one")
            op.add_argument("--out", help="also write the report to this JSON file")
        if operation == "submit":
            op.add_argument("--id", help="a fresh proposal id for this candidate")
            op.add_argument("--entry", choices=["implement", "compile", "deploy"],
                            help="the phase the files stand in for; every later phase runs with the frozen tools")
            op.add_argument("--file", action="append", default=[], metavar="NAME=PATH",
                            help="a file for one of the entry phase's declared outputs (or an earlier one's); repeatable")
            op.add_argument("--source", action="append", default=[], metavar="PATH",
                            help="source file that produced the submission; reviewed by coding discipline when enabled")
            op.add_argument("--param", action="append", default=[], metavar="KEY=JSON_OR_TEXT",
                            help="structured recipe parameter for attribution/param_diff; repeatable")
            op.add_argument("--diff-from", help="baseline proposal id for structured recipe param_diff")
            op.add_argument("--hypothesis", help="what this is and how it was made")
            op.add_argument("--reaffirm", metavar="ID",
                            help="instead of new files: ask again for a stored submission to be judged (one carried over "
                                 "by rebase, or one registered before a final rejection); nothing is copied")
            op.add_argument("--rationale", help="why submit it now; at most 400 characters")
            op.add_argument("--technique", default="submitted")
            op.add_argument("--advances", action="append", help="a goal requirement it advances; repeatable")
            op.add_argument("--run", action="store_true", help="then judge exactly this submission and stop")
            op.add_argument("--past-patience", metavar="WHY",
                            help="with --run, after early stopping: why this candidate is worth judging anyway (recorded)")
            op.add_argument("--timeout", type=float, default=86400, help="with --run: the coordinator's time limit")
            op.add_argument("--actor", help="defaults to the current OS user")
        if operation == "explore":
            source = op.add_mutually_exclusive_group(required=True)
            source.add_argument("--file", help="a proposal JSON; it is not registered and spends no budget")
            source.add_argument("--resume", metavar="NAME", help="continue an exploration that ran out of time")
            op.add_argument("--until", choices=["inventory", "reference", "profile", "hypothesis", "implement", "compile",
                                                "deploy", "public_quality", "public_performance"],
                            help="stop after this phase and its gate")
            op.add_argument("--timeout", type=float, default=3600)
            op.add_argument("--actor", help="defaults to the current OS user")
        if operation == "hotfix":
            op.add_argument("--stage", required=True, choices=["implement", "compile", "deploy"],
                            help="the producer phase whose tool files changed")
            op.add_argument("--reason", required=True, help="what was broken and what changed; in every later outcome")
            op.add_argument("--rerun", action="store_true",
                            help="abandon the open candidate (recorded) and register its hypothesis again under a fresh id")
            op.add_argument("--actor", help="defaults to the current OS user")
        if operation == "rebase":
            op.add_argument("--out", required=True, help="the successor campaign directory to create")
            op.add_argument("--reason", required=True, help="what changed; recorded in both campaigns")
            op.add_argument("--actor", help="defaults to the current OS user")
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
        if operation == "deliver":
            op.add_argument("--out", required=True, help="the delivery record to write, e.g. DELIVERY.json")
            op.add_argument("--artifact", action="append", default=[], metavar="NAME=PATH",
                            help="a receipted file of the candidate, relative to its workspace; repeatable")
            op.add_argument("--field", action="append", default=[], metavar="NAME=TEXT",
                            help="text the record states as given (a method, a claim, evidence); repeatable")
            op.add_argument("--nothing", action="store_true",
                            help="write a record of delivering nothing: declared artifacts null, --reason, reads used")
            op.add_argument("--reason", help="with --nothing: why nothing is delivered")
            op.add_argument("--candidate", help="defaults to the accepted candidate the campaign keeps")
            op.add_argument("--actor", help="defaults to the current OS user")
        if operation in ("retry-stage", "resolve"):
            op.add_argument("--reason", required=True, help="recorded in the campaign audit log")
            op.add_argument("--actor", help="defaults to the current OS user")
        if operation == "context":
            context_options(op)
        if operation == "status":
            op.add_argument("--since", help="poll with the previous decision cursor; use an empty cursor to start")
        if operation == "run":
            op.add_argument("--timeout", type=float, default=86400)
            op.add_argument("--only", metavar="ID", help="judge this one registered candidate and stop")
            op.add_argument("--past-patience", metavar="WHY",
                            help="with --only, after early stopping: why this candidate is worth judging anyway (recorded)")
            op.add_argument("--actor", help="defaults to the current OS user")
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
    probe = commands.add_parser("probe", help="read-only device inventory: an Android board (--adb) or an NVIDIA GPU (--cuda)")
    probe.add_argument("--adb", help="absolute adb path (Android board)")
    probe.add_argument("--serial", help="device serial (Android board)")
    probe.add_argument("--cuda", action="store_true", help="inventory an NVIDIA GPU with nvidia-smi (backend cuda-gpu)")
    probe.add_argument("--gpu", help="--cuda: GPU index or UUID; defaults to CUDA_VISIBLE_DEVICES, else the only GPU")
    probe.add_argument("--task", help="--cuda: the frozen task.json, to fill measurement_source and protocol_sha256")
    probe.add_argument("--nvidia-smi", default="nvidia-smi", help="--cuda: the nvidia-smi command")
    probe.add_argument("--require-clean", action="store_true",
                       help="--cuda: exit 3 when another process is on the GPU (for a lease acquire hook)")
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
            elif args.operation == "query":
                from . import index
                # Every query re-indexes the campaigns the project knows, so the index is never stale and a
                # deleted one rebuilds itself; --campaign adds campaigns not yet in the registry.
                refreshed = index.refresh(args.project, extra=args.campaign)
                camp_filter = args.campaign[0] if len(args.campaign) == 1 else None
                if args.target == "notes":
                    items = index.query_notes(args.project, kind=args.kind, open_only=args.open_only,
                                              text=args.text, campaign=camp_filter, limit=args.limit)
                elif args.target == "campaigns":
                    items = index.query_campaigns(args.project, status=args.status,
                                                  accepted=args.accepted, limit=args.limit)
                elif args.target == "leaderboard":
                    axes = []
                    for spec in args.pareto:
                        m_name, sep, m_dir = spec.rpartition(":")
                        if not sep or not m_name or m_dir not in ("min", "max"):
                            raise ValueError("--pareto takes METRIC:min or METRIC:max: " + spec)
                        axes.append((m_name, m_dir))
                    items = index.query_leaderboard(args.project, metric=args.metric, direction=args.direction,
                                                    pareto=axes or None, campaign=camp_filter, limit=args.limit,
                                                    include_stale=args.include_stale)
                else:
                    items = index.query_subtasks(args.project, entry_kind=args.kind, status=args.status,
                                                 failure=args.failure, technique=args.technique,
                                                 accepted=args.accepted, text=args.text,
                                                 campaign=camp_filter, limit=args.limit)
                result = {"project": str(Path(args.project).expanduser().resolve()),
                          "target": args.target, "count": len(items), "items": items, "refreshed": refreshed}
            elif args.operation == "start":
                result = Campaign.create(args.project, args.campaign).snapshot()
            elif args.operation == "replay":
                # Offline: reads the campaign's stored records only, so it works on a campaign whose frozen
                # inputs have drifted and never changes what the campaign decides.
                from . import verdicts
                from .runtime.kernel import atomic_json
                result = verdicts.replay(args.campaign, rules=[r for r in (args.rules or "").split(",") if r] or None,
                                         plugin=args.plugin, phase=args.phase)
                if args.out:
                    atomic_json(Path(args.out), result)
            else:
                campaign = Campaign(args.campaign)
                if args.operation == "status":
                    result = campaign.snapshot() if args.since is not None else campaign.guide()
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
                elif args.operation == "deliver":
                    named = dict(item.split("=", 1) if "=" in item else ("", item) for item in args.artifact)
                    fields = pairs(args.field, "--field takes NAME=TEXT, each name once")
                    if args.nothing:
                        if args.artifact or args.candidate:
                            raise ValueError("--nothing delivers no artifact and no candidate")
                        result = campaign.decline(args.out, reason=args.reason, fields=fields, actor=args.actor)
                    else:
                        if args.reason is not None:
                            raise ValueError("--reason belongs to --nothing; state anything else with --field NAME=TEXT")
                        result = campaign.deliver(args.out, named, candidate=args.candidate, actor=args.actor, fields=fields)
                elif args.operation == "explore":
                    result = campaign.explore(read(args.file) if args.file else None, until=args.until, resume=args.resume,
                                              timeout_s=args.timeout, actor=args.actor)
                elif args.operation == "rebase":
                    result = campaign.rebase(args.out, reason=args.reason, actor=args.actor)
                elif args.operation == "hotfix":
                    result = campaign.hotfix(args.stage, reason=args.reason, actor=args.actor, rerun=args.rerun)
                elif args.operation == "submit":
                    if args.reaffirm is not None:
                        if args.id or args.entry or args.file or args.hypothesis:
                            raise ValueError("--reaffirm judges stored bytes again: give no --id, --entry, --file or "
                                             "--hypothesis (to submit new files, use a fresh --id)")
                        target = args.reaffirm
                        result = campaign.reaffirm(target, rationale=args.rationale, actor=args.actor)
                    else:
                        absent = [flag for flag, value in (("--id", args.id), ("--entry", args.entry),
                                                           ("--file", args.file), ("--hypothesis", args.hypothesis))
                                  if not value]
                        if absent:
                            raise ValueError("infra submit needs %s (or --reaffirm ID for a stored submission)"
                                             % ", ".join(absent))
                        target = args.id
                        named = pairs(args.file, "--file takes NAME=PATH, each name once")
                        raw_params = pairs(args.param, "--param takes KEY=VALUE, each key once")
                        parsed_params = {}
                        for k, v in raw_params.items():
                            try:
                                parsed_params[k] = json.loads(v)
                            except ValueError:
                                parsed_params[k] = v
                        result = campaign.submit(args.id, args.entry, named, hypothesis=args.hypothesis,
                                                 rationale=args.rationale, technique=args.technique,
                                                 advances=args.advances, actor=args.actor, sources=args.source,
                                                 parameters=parsed_params or None, diff_from=args.diff_from)
                    if args.past_patience is not None and not args.run:
                        raise ValueError("--past-patience goes with --run")
                    if args.run:
                        try:
                            ran = campaign.run(timeout_s=args.timeout, only=target, past_patience=args.past_patience,
                                               actor=args.actor)
                        except ValueError as error:
                            if not str(error).startswith("E_EARLY_STOPPED"):
                                raise
                            # Stored and registered, not judged: say so with the submission, not instead of it.
                            print(json.dumps({"submitted": result, "judged": False, "category": "E_EARLY_STOPPED",
                                              "reason": str(error), "next": campaign.guide()["next"]},
                                             ensure_ascii=False, sort_keys=True))
                            raise SystemExit(1)
                        result = {"submitted": result, **campaign.guide(ran)}
                elif args.detach:
                    if sys.platform != "linux":
                        raise ValueError("campaign execution requires Linux")
                    campaign.verify()
                    if args.only:
                        campaign.runnable(args.only)
                    command = [sys.executable, "-m", "oak_forge", "infra", "run", "--campaign", str(campaign.root),
                               "--timeout", str(args.timeout)] + (["--only", args.only] if args.only else []) \
                              + (["--past-patience", args.past_patience] if args.past_patience else [])
                    if args.model:
                        command += ["--model", args.model, "--base-url", args.base_url]
                    with (campaign.root / "coordinator.log").open("ab", buffering=0) as output:
                        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                                start_new_session=True, close_fds=True)
                    result = {"coordinator_started": True, "pid": proc.pid, "campaign": str(campaign.root)}
                else:
                    from .router import Router
                    router = Router(args.model, args.base_url) if args.model else None
                    result = campaign.guide(campaign.run(timeout_s=args.timeout, router=router, only=args.only,
                                                         past_patience=args.past_patience, actor=args.actor))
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
            from . import platform
            if args.cuda == bool(args.adb or args.serial):
                raise ValueError("probe takes either --cuda or --adb with --serial")
            if args.cuda:
                result = platform.cuda(args.output, args.gpu, args.task, args.nvidia_smi)
                if args.require_clean and result["foreign_processes"]:
                    print(json.dumps(result, indent=2, ensure_ascii=False))
                    raise SystemExit(3)
            else:
                result = platform.probe(args.adb, args.serial, args.output)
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
