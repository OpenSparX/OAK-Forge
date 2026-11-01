"""Deterministic CPU fixtures for demonstrating the Agent Worker protocol."""
import argparse
import json
from pathlib import Path

from oak_forge.artifacts import ArtifactStore
from oak_forge.worker import WorkerContext


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["plan", "engineer", "review", "evaluate", "archive"])
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--settings", required=True, type=Path)
    args = parser.parse_args()
    context = WorkerContext.from_environment()
    settings = json.loads(args.settings.read_text())
    context.observe({"role": args.stage, "fixture": "deterministic_cpu_no_model_or_API"})
    if args.stage == "plan":
        context.output("plan", {"method": settings["method"], "sizes": settings["sizes"]})
    elif args.stage == "engineer":
        plan = json.loads((args.workspace / "plan.json").read_text())
        values = [n * (n - 1) * (2 * n - 1) // 6 for n in plan["sizes"]]
        if plan["method"] == "broken":
            values = [v + 1 for v in values]
        elif plan["method"] != "formula":
            raise ValueError("unregistered demo candidate method")
        context.output("candidate", {"sizes": plan["sizes"], "values": values})
    elif args.stage == "review":
        candidate = json.loads((args.workspace / "candidate.json").read_text())
        passed = len(candidate["values"]) == len(settings["sizes"]) and candidate["sizes"] == settings["sizes"]
        context.output("review", {"passed": passed, "scope": "schema and expected case coverage"})
    elif args.stage == "evaluate":
        candidate = json.loads((args.workspace / "candidate.json").read_text())
        review = json.loads((args.workspace / "review.json").read_text())
        reference = [sum(k * k for k in range(n)) for n in settings["sizes"]]
        context.output("measurements", {"all_cases_match": candidate["values"] == reference,
                                         "review_passed": review["passed"] is True})
    else:
        artifact = ArtifactStore(args.workspace / "cas").put(args.workspace / "candidate.json",
                    context.job_id, {"job_id": context.job_id, "fixture": "deterministic_cpu"})
        context.output("archive", artifact)


if __name__ == "__main__":
    main()
