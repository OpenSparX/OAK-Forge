"""Is a candidate's produced artifact byte-identical to one this campaign already judged? (E_NO_OP)

A candidate whose implement/compile/deploy outputs have exactly the bytes of a candidate that was
already measured would be measured again for nothing, and its final evaluation would spend a
held-out read on bytes that already have a verdict. In an 8B QAT run, 36 low-learning-rate steps
never crossed a rounding threshold and the exported 4-bit codes equalled the parent's: the whole
multi-suite evaluation would have measured the parent again. This stage runs before the first
measurement and stops such a candidate. It compares bytes only; a domain notion of "no change"
(codes equal although the files differ) belongs in a project gate.
"""
import argparse
import json
from pathlib import Path

from .runtime.kernel import atomic_json, digest

CATEGORY = "E_NO_OP"


def _judged(root, candidate_id):
    """Outcomes of the candidates this campaign judged, oldest first; abandoned ones are not judged."""
    outcomes = []
    for path in sorted((root / "candidates").glob("*/outcome.json")):
        if path.parent.name == candidate_id:
            continue
        outcome = json.loads(path.read_text())
        if "resolution" not in outcome:
            outcomes.append(outcome)
    return sorted(outcomes, key=lambda outcome: outcome["sequence"])


def compare(campaign_root, candidate_id, workspace, artifacts):
    """{candidate_id, artifacts: {path: sha256}, missing, compared, same_as}. `same_as` names the first
    judged candidate whose receipted outputs at these paths have exactly these bytes, or is None."""
    root, workspace = Path(campaign_root).resolve(), Path(workspace).resolve()
    mine, missing = {}, []
    for relative in artifacts:
        path = workspace / relative
        if path.is_file():
            mine[relative] = digest(path)
        else:
            missing.append(relative)
    result = {"candidate_id": candidate_id, "artifacts": mine, "missing": missing, "compared": [], "same_as": None}
    if missing or not mine:
        return result  # nothing to compare, so nothing is concluded
    for outcome in _judged(root, candidate_id):
        folder = root / "candidates" / outcome["candidate_id"]
        receipted = {}
        for receipt in sorted((folder / "receipts").glob("*.json")):
            for item in json.loads(receipt.read_text()).get("outputs", []):
                receipted[str(Path(item["path"]).resolve())] = item["sha256"]
        result["compared"].append(outcome["candidate_id"])
        if all(receipted.get(str((folder / relative).resolve())) == sha for relative, sha in mine.items()):
            result["same_as"] = outcome["candidate_id"]
            break
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog="oak_forge.noop", description=__doc__)
    parser.add_argument("--campaign", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--artifact", action="append", required=True)
    args = parser.parse_args(argv)
    value = compare(args.campaign, args.candidate, args.workspace, args.artifact)
    value.update(no_op=value["same_as"] is not None, category=CATEGORY if value["same_as"] else None)
    atomic_json(Path(args.result), value)
    print(json.dumps({"no_op": value["no_op"], "same_as": value["same_as"]}))
    if value["no_op"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
