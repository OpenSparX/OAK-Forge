"""JSON CLI; commands never accept a shell string for job execution."""
import argparse
import json
import sys
from .kernel import Kernel, RuntimeErrorCode, execute


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--root", required=True)
    sub = p.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--resources", help="JSON file mapping resource names to absolute lock paths")
    init.add_argument("--serial", default="unspecified")
    init.add_argument("--policy", help="JSON file with requires/implies/yields_to resource relations")
    submit = sub.add_parser("submit")
    submit.add_argument("--spec", required=True, help="JSON spec file")
    submit.add_argument("--no-launch", action="store_true")
    status = sub.add_parser("status")
    status.add_argument("job_id", nargs="?")
    tail = sub.add_parser("tail")
    tail.add_argument("job_id")
    tail.add_argument("--offset", type=int, default=0)
    tail.add_argument("--limit", type=int, default=65536)
    events = sub.add_parser("events")
    events.add_argument("--after", type=int, default=0)
    events.add_argument("--job-id")
    cancel = sub.add_parser("cancel")
    cancel.add_argument("job_id")
    cancel.add_argument("--message-id", required=True)
    cancel.add_argument("--reason", default="")
    for kind in ("steer", "observe"):
        message = sub.add_parser(kind)
        message.add_argument("job_id")
        message.add_argument("--message-id", required=True)
        message.add_argument("--payload", required=True, help="JSON object, treated as data")
    pending = sub.add_parser("pending-steering")
    pending.add_argument("job_id")
    ack = sub.add_parser("ack-steering")
    ack.add_argument("job_id")
    ack.add_argument("message_ids", nargs="+")
    candidate = sub.add_parser("register-candidate")
    candidate.add_argument("candidate_id")
    candidate.add_argument("--task-id", required=True)
    candidate.add_argument("--revision", type=int, required=True)
    candidate.add_argument("--manifest", required=True)
    artifact = sub.add_parser("artifact")
    artifact.add_argument("job_id")
    artifact.add_argument("--id", required=True)
    artifact.add_argument("--path", required=True)
    artifact.add_argument("--sha256")
    sub.add_parser("reconcile")
    for kind in ("_run", "_exec"):
        command = sub.add_parser(kind)
        command.add_argument("job_id")
    args = p.parse_args()
    try:
        if args.command == "init":
            resources = json.load(open(args.resources)) if args.resources else None
            policy = json.load(open(args.policy)) if args.policy else None
            kernel = Kernel.initialize(args.root, resources, args.serial, policy)
            result = {"initialized": True, "root": str(kernel.root), "config": kernel.config}
        else:
            kernel = Kernel(args.root)
            if args.command == "submit":
                result = kernel.submit(json.load(open(args.spec)), not args.no_launch)
            elif args.command == "status":
                result = kernel.status(args.job_id)
            elif args.command == "tail":
                result = kernel.tail(args.job_id, args.offset, args.limit)
            elif args.command == "events":
                result = kernel.events(args.after, args.job_id)
            elif args.command == "cancel":
                result = kernel.cancel(args.job_id, args.message_id, args.reason)
            elif args.command in ("steer", "observe"):
                result = kernel.message(args.command, args.job_id, args.message_id, json.loads(args.payload))
            elif args.command == "pending-steering":
                result = kernel.pending_steering(args.job_id)
            elif args.command == "ack-steering":
                kernel.acknowledge_steering(args.job_id, args.message_ids)
                result = {"acked": args.message_ids}
            elif args.command == "register-candidate":
                result = kernel.register_candidate(args.candidate_id, args.task_id, args.revision,
                                                   json.load(open(args.manifest)))
            elif args.command == "artifact":
                result = kernel.artifact(args.job_id, args.id, args.path, args.sha256)
            elif args.command == "reconcile":
                result = kernel.reconcile()
            elif args.command == "_run":
                kernel.run(args.job_id)
                return
            else:
                execute(args.root, args.job_id)
                return
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except RuntimeErrorCode as error:
        print(json.dumps({"error": error.code, "detail": str(error)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
