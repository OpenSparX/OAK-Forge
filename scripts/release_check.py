"""Check the standalone product tree, never the surrounding user's workspace."""
from pathlib import Path
import json
import re
import sys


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
    print(json.dumps({"pass": not errors, "files_checked": count, "errors": errors}))
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main())
