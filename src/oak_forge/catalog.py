"""Select domain Skills by declared applicability, never by keyword guesses."""
from __future__ import annotations

import json
from pathlib import Path

from .skills import inventory
from .runtime.kernel import digest


def field(value, name):
    for part in name.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


def select(roots: list[str], task: dict, overrides: dict | None = None) -> dict:
    result = {"selected": [], "requires_review": [], "excluded": []}
    for item in inventory(roots):
        path = Path((overrides or {}).get(item["name"], Path(item["path"]).with_name("oak-skill.json"))).resolve()
        row = {**item, "metadata_path": str(path)}
        if not path.is_file():
            row.update(reason="applicability_metadata_missing")
            result["requires_review"].append(row)
            continue
        meta = json.loads(path.read_text())
        if meta.get("schema_version") != 1 or not isinstance(meta.get("applies_to"), dict):
            raise ValueError("invalid Skill applicability metadata: " + item["name"])
        if not isinstance(meta.get("phases"), list) or not meta["phases"]:
            raise ValueError("Skill phases required: " + item["name"])
        row.update(metadata=meta, metadata_sha256=digest(path), resources=[])
        mismatch, unknown = [], []
        for key, allowed in meta["applies_to"].items():
            if key not in {"kind", "target.backend", "target.htp_arch", "target.soc_model", "target.sdk_version",
                           "workload.family", "workload.precision", "workload.io_contract", "scope"}:
                raise ValueError("unsupported applicability field: " + key)
            if not isinstance(allowed, list) or not allowed or any(not isinstance(v, str) for v in allowed):
                raise ValueError("nonempty applicability value list required: " + key)
            actual = field(task, key)
            if "*" in allowed:
                continue
            if actual in (None, "", "unconfirmed"):
                unknown.append(key)
            elif actual not in allowed:
                mismatch.append({"field": key, "actual": actual, "allowed": allowed})
        for key in meta.get("requires", []):
            if field(task, key) in (None, "", "unconfirmed"):
                unknown.append(key)
        if mismatch:
            row.update(reason="target_or_task_mismatch", mismatches=mismatch)
            result["excluded"].append(row)
            continue
        if unknown:
            row.update(reason="required_context_missing", missing=sorted(set(unknown)))
            result["requires_review"].append(row)
            continue
        root = Path(item["path"]).parent.resolve()
        for relative in meta.get("resources", []):
            resource = (root / relative).resolve(strict=True)
            if not resource.is_relative_to(root) or not resource.is_file():
                raise ValueError("Skill resource escapes its root")
            row["resources"].append({"path": str(resource), "sha256": digest(resource)})
        row.update(reason="declared_applicability_matched")
        result["selected"].append(row)
    return result


def pins(selected: list[dict]) -> list[dict]:
    values = []
    for item in selected:
        values.extend([{"path": item["path"], "sha256": item["sha256"]},
                       {"path": item["metadata_path"], "sha256": item["metadata_sha256"]}])
        values.extend(item["resources"])
    return values
