"""Explicit local Skill discovery and content pinning; never import Skill code."""
from __future__ import annotations

import hashlib
from pathlib import Path


def inventory(roots: list[str]) -> list[dict]:
    result, names, seen = [], {}, set()
    for root in roots:
        base = Path(root).expanduser().resolve(strict=True)
        paths = [base] if base.is_file() else sorted(base.rglob("SKILL.md"))
        for path in paths:
            path = path.resolve(strict=True)
            if path in seen:
                continue
            if base.is_dir() and not path.is_relative_to(base):
                raise ValueError("Skill symlink escapes declared root")
            seen.add(path)
            content = path.read_bytes()
            text = content.decode("utf-8")
            fields = {}
            if not text.startswith("---\n") or "\n---" not in text[4:]:
                raise ValueError(f"Skill frontmatter missing: {path}")
            for line in text.split("\n---", 1)[0].splitlines()[1:]:
                if ":" in line and not line.startswith(" "):
                    key, value = line.split(":", 1)
                    fields[key] = value.strip().strip("\"'")
            name = fields.get("name", "")
            if not name or not fields.get("description"):
                raise ValueError(f"Skill name/description missing: {path}")
            if name in names and names[name] != path:
                raise ValueError(f"Duplicate Skill name: {name}")
            names[name] = path
            result.append({"name": name, "description": fields["description"],
                           "path": str(path), "sha256": hashlib.sha256(content).hexdigest()})
    return sorted(result, key=lambda item: item["name"])


def verify(items: list[dict]) -> None:
    for item in items:
        if hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError("Skill content changed: " + item["name"])
