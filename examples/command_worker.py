"""Wrap a configured foreground tool; it must create the declared outputs."""
import argparse
from oak_forge.worker import WorkerContext


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--command-id", required=True)
    parser.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
    if not argv:
        parser.error("provide a tool argv after --")
    context = WorkerContext.from_environment()
    receipt = context.command(args.command_id, argv)
    context.observe({"foreground_tool_completed": True, "receipt": receipt["receipt_path"]})


if __name__ == "__main__":
    main()
