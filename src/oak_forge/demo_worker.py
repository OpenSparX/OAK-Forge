"""CPU synthetic pipeline used to exercise orchestration, never NPU inference."""
import argparse
import json
import os
from pathlib import Path

from .artifacts import ArtifactStore


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["prepare", "execute", "evaluate", "archive"])
    parser.add_argument("--workspace", required=True)
    args = parser.parse_args()
    root = Path(args.workspace)
    if args.stage == "prepare":
        result = {"kind": "synthetic_cpu_demo", "values": list(range(32))}
        name = "input.json"
    elif args.stage == "execute":
        source = json.loads((root / "input.json").read_text())
        result = {"kind": "synthetic_cpu_demo", "values": [2 * x + 1 for x in source["values"]]}
        name = "output.json"
    elif args.stage == "evaluate":
        source = json.loads((root / "input.json").read_text())
        output = json.loads((root / "output.json").read_text())
        result = {"matches": sum(y == x + x + 1 for x, y in zip(source["values"], output["values"])),
                  "count": len(output["values"]), "synthetic": output["kind"] == "synthetic_cpu_demo"}
        name = "measurements.json"
    else:
        result = ArtifactStore(root / "cas").put(root / "output.json",
                    os.environ["NPU_RUNTIME_JOB_ID"], {"kind": "synthetic_cpu_demo"})
        name = "archive.json"
    (root / name).write_text(json.dumps(result, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
