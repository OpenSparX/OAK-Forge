"""Publish files submitted to a campaign as the outputs of the phase they enter at.

This is the stage that stands in for the phases a submission replaces. It copies the campaign's
stored copies (fixed when the work was submitted) to the paths those phases declare, checks
every byte on the way, and writes the entry phase's record unless the submission supplied it.
It runs no project code: what the submitted files are is decided by the frozen tools after it.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import time

from . import discipline, infra
from .runtime.kernel import atomic_json, digest


def _review_submission_sources(task, files_map, extra_sources, skip=()):
    """Run coding-discipline review on submitted source files when the task enables discipline.

    Returns (resolved_extra_sources, review_dict_or_None). Raises ValueError before any bytes are
    copied into the campaign if unmarked violations exist or required sources are missing.
    """
    resolved_extra = []
    for raw in extra_sources or ():
        path = Path(raw["path"] if isinstance(raw, dict) else raw).expanduser().resolve()
        if not path.is_file():
            raise ValueError("submitted source is not a file: %s" % path)
        resolved_extra.append((path, raw.get("sha256") if isinstance(raw, dict) else None))
    disc = task.get("discipline")
    if not isinstance(disc, dict):
        return resolved_extra, None
    scannable = [p for p, _ in resolved_extra if discipline.language(p)]
    scannable += [p for p in files_map.values() if discipline.language(p) and p not in scannable]
    if disc.get("require_submission_sources") and not scannable:
        raise ValueError("discipline.require_submission_sources is enabled: supply --source PATH for source review")
    if not scannable:
        return resolved_extra, None
    gates = set((task.get("acceptance") or {}).get("gates", {}))
    # Local modules the submitted files import are reviewed too: in V0.4 a kernel whose fallback sat in
    # an imported helper passed unless the helper was also named with --source.
    result = discipline.review(scannable, disc.get("fallbacks") or {}, gates=gates,
                               references=disc.get("reference_symbols", ()), imports=True, skip=skip)
    if result["violations"]:
        sample = "; ".join("%s:%d %s" % (v["file"], v["line"], v["rule"]) for v in result["violations"][:3])
        raise ValueError("submitted source failed coding discipline (%s): fix the line or mark it "
                         "oak-fallback: <id> and declare <id> in task.json discipline.fallbacks" % sample)
    return resolved_extra, {"passed": True, "files": result["files"], "sha256": result["sha256"],
                            "fallbacks": result["fallbacks"],
                            **{key: result[key] for key in ("followed", "notes") if key in result}}


def store_submission(root, proposal_id, entry, task, tools, files, actor, carried_from=None, sources=None, skip=()):
    """Copy submitted files (and optional source files) into the campaign and fix their bytes in a manifest."""
    slots = infra.submission_slots(task, tools, entry)
    if not isinstance(files, dict) or not files:
        raise ValueError("name at least one file to submit: --file NAME=PATH")
    unknown = sorted(name for name in files if name not in slots)
    if unknown:
        raise ValueError("a submission entering at %s may supply %s; not %s"
                         % (entry, ", ".join(sorted(slots)), ", ".join(unknown)))
    missing = sorted(name for name, slot in slots.items() if slot["required"] and name not in files)
    if missing:
        raise ValueError("a submission entering at %s must supply %s: later stages read it" % (entry, ", ".join(missing)))
    resolved_files = {}
    for name, value in files.items():
        path = Path(value["path"] if isinstance(value, dict) else value).expanduser().resolve()
        if not path.is_file():
            raise ValueError("submitted %s is not a file: %s" % (name, path))
        resolved_files[name] = path
    resolved_sources, review_result = _review_submission_sources(task, resolved_files, sources, skip)
    folder = Path(root) / "submissions" / proposal_id
    folder.mkdir(parents=True, exist_ok=False)
    stored = []
    for name, source in sorted(resolved_files.items()):
        copy = folder / (name + "--" + Path(slots[name]["target"]).name)
        shutil.copyfile(source, copy)
        os.chmod(copy, 0o444)
        actual = digest(copy)
        expected = files[name].get("sha256") if isinstance(files[name], dict) else None
        if expected is not None and actual != expected:
            raise ValueError("submitted %s changed before it could be stored again" % name)
        stored.append({"name": name, "phase": slots[name]["phase"], "target": slots[name]["target"],
                       "stored": str(copy), "sha256": actual, "source": str(source)})
    stored_sources = []
    if resolved_sources:
        src_dir = folder / "sources"
        src_dir.mkdir(parents=True, exist_ok=True)
        for idx, (src_path, expected) in enumerate(resolved_sources):
            copy = src_dir / ("%02d--%s" % (idx, src_path.name))
            shutil.copyfile(src_path, copy)
            os.chmod(copy, 0o444)
            actual = digest(copy)
            if expected is not None and actual != expected:
                raise ValueError("submitted source changed before it could be stored: %s" % src_path)
            stored_sources.append({"source": str(src_path), "stored": str(copy), "sha256": actual})
    manifest = {"schema_version": 1, "id": proposal_id, "entry": entry, "record": infra.OUTPUTS[entry],
                "replaces": infra.submission_replaces(task, entry), "files": stored,
                "submitted_at": time.time(), "submitted_by": actor,
                **({"sources": stored_sources} if stored_sources else {}),
                **({"discipline_review": review_result} if review_result is not None else {}),
                **({"carried_from": carried_from} if carried_from else {})}
    atomic_json(folder / "submission.json", manifest)
    return {"entry": entry, "manifest": str(folder / "submission.json"), "sha256": digest(folder / "submission.json")}


def submission_intact(proposal):
    """Are the manifest and the stored copies of a submission still the bytes that were submitted?"""
    try:
        path = Path(proposal["submission"]["manifest"])
        if digest(path) != proposal["submission"]["sha256"]:
            return False
        manifest = json.loads(path.read_text())
        files_ok = all(digest(item["stored"]) == item["sha256"] for item in manifest["files"])
        sources_ok = all(digest(item["stored"]) == item["sha256"] for item in manifest.get("sources", []))
        return files_ok and sources_ok
    except (OSError, ValueError, KeyError, TypeError):
        return False


def publish(manifest_path, workspace):
    manifest_path, workspace = Path(manifest_path).resolve(), Path(workspace).resolve()
    manifest = json.loads(manifest_path.read_text())
    files, entry = manifest["files"], manifest["entry"]
    for item in files:
        stored = Path(item["stored"])
        if digest(stored) != item["sha256"]:
            raise ValueError("submitted file changed after it was submitted: " + item["name"])
        target = (workspace / item["target"]).resolve()
        if not target.is_relative_to(workspace) or target == workspace:
            raise ValueError("submitted file would land outside the workspace: " + item["name"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(stored, target)
        if digest(target) != item["sha256"]:
            raise ValueError("submitted file was not copied intact: " + item["name"])
    record = manifest["record"]
    if record not in {item["name"] for item in files}:
        # The phase's own record, written by the framework: what entered here and from where.
        atomic_json(workspace / (record + ".json"), {
            "submitted": True, "entry": entry, "replaces": manifest["replaces"],
            "files": {item["name"]: {"sha256": item["sha256"], "path": str(workspace / item["target"])} for item in files},
            "submitted_by": manifest.get("submitted_by"),
            "note": "made outside the campaign; the frozen tools of every later phase judge these bytes"})
    return {"published": [item["name"] for item in files], "entry": entry}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--workspace", required=True)
    args = parser.parse_args(argv)
    print(json.dumps(publish(args.manifest, args.workspace)))


if __name__ == "__main__":
    main()
