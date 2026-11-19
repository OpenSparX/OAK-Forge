"""Check the standalone product tree, never the surrounding user's workspace."""
from pathlib import Path
import hashlib
import json
import re
import sys


def manifest_state(root):
    """Compare the tree against the release this repository records.

    Without this the check passed while files it had itself recorded differed, so "release
    check passed" said nothing about which version of the deciding arithmetic was present.
    A listed file that is gone is a packaging error; a listed file whose bytes changed is
    ordinary development between releases and is reported, not failed.
    """
    path = root / "evidence/release-validation.json"
    if not path.is_file():
        return {"manifest": None, "note": "no recorded release to compare against"}, []
    recorded = json.loads(path.read_text())
    files = recorded.get("source_files_sha256") or {}
    changed, absent = [], []
    for name, sha in sorted(files.items()):
        file = root / name
        if not file.is_file():
            absent.append(name)
        elif hashlib.sha256(file.read_bytes()).hexdigest() != sha:
            changed.append(name)
    return ({"manifest": "evidence/release-validation.json", "release": recorded.get("release"),
             "recorded": len(files), "matched": len(files) - len(changed) - len(absent),
             "changed": changed, "absent": absent,
             "note": "changed files are expected between releases; record a new release to make them verifiable"},
            [[name, "release_manifest_file_absent"] for name in absent])


def main():
    root = Path(__file__).resolve().parents[1]
    excluded = {".git", ".venv", ".forge", "build", "dist", "__pycache__", ".pytest_cache"}
    patterns = [re.compile(rb"-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----"),
                re.compile(rb"\bsk-[A-Za-z0-9_-]{16,}"),
                re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")]
    private_paths = [b"/Users/", b"/ve-remi-", b"/vepfs/xai_lab/", b"/root/.ssh/"]
    # This checker names the patterns it rejects, so don't scan its own literal
    # path list; credentials are still scanned in this file.
    errors, count = [], 0
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in excluded or part.endswith(".egg-info") for part in relative.parts):
            continue
        if not path.is_file():
            continue
        count += 1
        raw = path.read_bytes()
        if path.is_symlink() or path.stat().st_size > 2 << 20:
            errors.append([str(relative), "symlink_or_oversize"])
        if path.suffix.lower() in {".pem", ".key", ".safetensors", ".onnx", ".dlc", ".pte", ".bin", ".raw", ".npy", ".npz", ".sqlite"}:
            errors.append([str(relative), "non-source_asset"])
        if any(pattern.search(raw) for pattern in patterns):
            errors.append([str(relative), "credential_pattern"])
        if path != Path(__file__).resolve() and any(value in raw for value in private_paths):
            errors.append([str(relative), "private_host_path"])
    for path in (root / "skills").rglob("*"):
        if not path.is_file():
            continue
        bundled = root / "src/oak_forge/data/skills" / path.relative_to(root / "skills")
        if not bundled.exists() or path.read_bytes() != bundled.read_bytes():
            errors.append([str(path.relative_to(root)), "bundled_skill_drift"])
    for path in [root / "README.md", root / "NOTICE.md", *sorted((root / "docs").glob("*.md"))]:
        for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", path.read_text()):
            if target.startswith(("https://", "http://", "mailto:", "#")):
                continue
            file = target.split("#", 1)[0]
            if not (path.parent / file).is_file():
                errors.append([str(path.relative_to(root)), "broken_document_link:" + target])
    release, manifest_errors = manifest_state(root)
    errors += manifest_errors
    print(json.dumps({"pass": not errors, "files_checked": count, "release_manifest": release, "errors": errors}))
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main())
