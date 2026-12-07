"""Campaign delivery and decline records with cryptographic receipt verification."""
from __future__ import annotations

import json
from pathlib import Path
import time

from . import infra
from .runtime.kernel import atomic_json, digest


def _read(path):
    return json.loads(Path(path).read_text())


def validate_stated(fields, taken, required=()):
    """Validate what the deliverer states in the record: name -> text, checked for shape only."""
    fields = dict(fields or {})
    for name, value in fields.items():
        if not isinstance(name, str) or not infra.DELIVERY_NAME.fullmatch(name) or name in infra.DELIVERY_RESERVED:
            raise ValueError("invalid delivery field name: %r (letters, digits, _ . -; not %s)"
                             % (name, ", ".join(sorted(infra.DELIVERY_RESERVED))))
        if name in taken:
            raise ValueError("delivery field %s is also an artifact name" % name)
        if not isinstance(value, str) or not value.strip() or len(value) > 4000:
            raise ValueError("delivery field %s needs 1-4000 characters of text" % name)
    missing = [name for name in required if name not in fields]
    if missing:
        raise ValueError("this task's delivery record needs %s: --field NAME=TEXT for each" % ", ".join(missing))
    return fields


def deliver_candidate(campaign, out, artifacts, candidate=None, actor=None, fields=None):
    """Write a delivery record for an accepted candidate, or refuse."""
    spec = campaign.frozen["task"].get("delivery", {})
    missing = [name for name in spec.get("artifacts", []) if name not in (artifacts or {})]
    if missing:
        raise ValueError("this task's delivery record needs the artifact(s) %s: --artifact NAME=PATH for each"
                         % ", ".join(missing))
    fields = validate_stated(fields, set(artifacts or {}), spec.get("fields", []))
    found = campaign.drift()
    if found:
        raise ValueError("cannot deliver: frozen inputs changed since the verdict (%s); re-measure in a new campaign"
                         % "; ".join(found[:3]))
    accepted = [outcome for outcome in campaign.outcomes() if outcome["accepted"]]
    if candidate is None:
        best = campaign.best(accepted_only=True)
        candidate = best["candidate_id"] if best else None
    if candidate is None:
        raise ValueError("cannot deliver: this campaign has no accepted candidate")
    if candidate not in {outcome["candidate_id"] for outcome in accepted}:
        raise ValueError("cannot deliver: %s is not an accepted candidate of this campaign" % candidate)
    if not artifacts:
        raise ValueError("name at least one artifact to deliver: --artifact NAME=PATH")
    folder = campaign.root / "candidates" / candidate
    receipt_path = folder / "receipts" / "evaluate.json"
    try:
        receipt = _read(receipt_path)
        binding = receipt["acceptance"]["binding"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("cannot deliver: the evaluation receipt of %s is missing or unreadable" % candidate) from None
    if not receipt.get("passed"):
        raise ValueError("cannot deliver: the evaluation receipt of %s does not accept it" % candidate)
    receipted = {}
    for name, entry in binding["candidate_receipts"].items():
        path = folder / "receipts" / (name + ".json")
        if not path.is_file() or digest(path) != entry["sha256"]:
            raise ValueError("cannot deliver: receipt %s changed after the verdict" % name)
        for item in entry["outputs"]:
            receipted[str(Path(item["path"]).resolve())] = item["sha256"]
    for item in receipt["outputs"]:
        receipted[str(Path(item["path"]).resolve())] = item["sha256"]
    delivered = {}
    for name, relative in artifacts.items():
        if name in ("oak_forge",) or not name:
            raise ValueError("invalid artifact name: " + repr(name))
        path = (folder / relative).resolve()
        if not path.is_relative_to(folder.resolve()) or not path.is_file():
            raise ValueError("cannot deliver %s: %s is not a file in the candidate workspace" % (name, relative))
        actual = digest(path)
        if receipted.get(str(path)) != actual:
            raise ValueError("cannot deliver %s: %s is not receipted work that the final verdict judged, or changed since"
                             % (name, relative))
        delivered[name] = {"path": str(path), "sha256": actual}
    record = {**{name: item["path"] for name, item in delivered.items()}, **fields,
              "oak_forge": {"campaign": str(campaign.root), "campaign_sha256": campaign.identity, "candidate_id": candidate,
                            "evaluation_receipt": {"path": str(receipt_path), "sha256": digest(receipt_path)},
                            "platform": binding.get("platform", {}), "artifacts": delivered,
                            **({"stated": {"fields": sorted(fields),
                                           "note": "written as the deliverer gave them; the framework did not check them"}}
                               if fields else {}),
                            "delivered_at": time.time(), "delivered_by": actor}}
    upstream = [link for link in campaign._upstream_state() if link.get("stale")]
    if upstream:
        record["oak_forge"]["upstream_stale"] = upstream
    proposal = _read(folder / "proposal.json")
    if "submission" in proposal:
        manifest = _read(Path(proposal["submission"]["manifest"]))
        reviewed = manifest.get("discipline_review")
        record["oak_forge"]["submission"] = {
            "entry": manifest["entry"], "replaces": manifest["replaces"],
            "files": [{key: item[key] for key in ("name", "sha256", "source")} for item in manifest["files"]],
            "submitted_by": manifest.get("submitted_by"),
            "discipline_reviewed": bool(reviewed),
            **({"reviewed_sources": reviewed["sha256"]} if reviewed else {}),
            "note": ("made outside the campaign; submitted source files passed framework coding-discipline review"
                     if reviewed else
                     "made outside the campaign: the phases it replaces, and any review of how the files were made, "
                     "ran outside the framework and are not covered by this record")}
    chosen = next(outcome for outcome in accepted if outcome["candidate_id"] == candidate)
    if chosen.get("hotfixes"):
        # The producer tools this candidate ran were re-pinned after the freeze (infra hotfix): which, why, by whom.
        record["oak_forge"]["hotfixes"] = chosen["hotfixes"]
    limit = campaign.frozen["task"]["budget"].get("holdout_uses")
    if limit is not None:
        record["oak_forge"]["holdout"] = {"set": campaign.frozen["task"]["budget"].get("holdout_set", "default"),
                                          "budget": limit, "reads_used": campaign._holdout_used(),
                                          "reads_before_verdict": chosen.get("holdout_reads_before")}
    target = Path(out).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(target, record)
    campaign._audit({"event": "deliver", "candidate_id": candidate, "out": str(target),
                     "artifacts": delivered, **({"fields": sorted(fields)} if fields else {}), "actor": actor})
    return record


def decline_delivery(campaign, out, *, reason, fields=None, actor=None):
    """Write a record of delivering nothing: declared artifacts null, reason, and budget spent."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("a record of no delivery needs a reason: --reason TEXT")
    if len(reason) > 4000:
        raise ValueError("the reason is at most 4000 characters")
    spec = campaign.frozen["task"].get("delivery", {})
    fields = validate_stated(fields, set(spec.get("artifacts", [])))
    state, budget, drift = campaign.snapshot(), campaign.budget(), campaign.drift()
    accepted = [outcome["candidate_id"] for outcome in campaign.outcomes() if outcome["accepted"]]
    record = {**{name: None for name in spec.get("artifacts", [])}, "reason": reason.strip(), **fields,
              "oak_forge": {"campaign": str(campaign.root), "campaign_sha256": campaign.identity, "delivered": False,
                            "status": state.get("status"), "candidates_used": budget["candidates_used"],
                            **({"accepted_candidates": accepted} if accepted else {}),
                            **({"drift": drift[:3]} if drift else {}),
                            **({"stated": {"fields": sorted(fields),
                                           "note": "written as the deliverer gave them; the framework did not check them"}}
                               if fields else {}),
                            "declined_at": time.time(), "declined_by": actor}}
    if "holdout_uses" in budget:
        record["oak_forge"]["holdout"] = {"set": campaign.frozen["task"]["budget"].get("holdout_set", "default"),
                                          "budget": budget["holdout_uses"], "reads_used": budget["holdout_used"]}
    target = Path(out).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(target, record)
    campaign._audit({"event": "decline", "out": str(target), "actor": actor})
    return record
