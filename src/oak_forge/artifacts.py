"""Content-addressed bytes with separate immutable producer lineage."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil


class ArtifactStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _hash(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(4 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def _sync(path: Path) -> None:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def put(self, source: str | Path, lineage_id: str, producer: dict) -> dict:
        source = Path(source)
        if source.is_symlink() or not source.is_file() or not lineage_id:
            raise ValueError("regular source and nonempty lineage required")
        incoming = self.root / (".incoming-" + secrets.token_hex(12))
        try:
            with source.open("rb") as src, incoming.open("xb") as dst:
                shutil.copyfileobj(src, dst, 4 << 20)
                dst.flush()
                os.fsync(dst.fileno())
            digest = self._hash(incoming)
            blob = self.root / "objects" / digest[:2] / digest
            blob.parent.mkdir(parents=True, exist_ok=True)
            self._sync(blob.parent.parent)
            self._sync(self.root)
            try:
                os.link(incoming, blob)
            except FileExistsError:
                if blob.is_symlink() or self._hash(blob) != digest:
                    raise ValueError("existing object corrupted")
            self._sync(blob.parent)
            record = {"lineage_id": lineage_id, "sha256": digest,
                      "bytes": incoming.stat().st_size, "producer": producer}
            folder = self.root / "lineage"
            folder.mkdir(exist_ok=True)
            target = folder / (hashlib.sha256(lineage_id.encode()).hexdigest() + ".json")
            temporary = folder / (".new-" + secrets.token_hex(12))
            try:
                with temporary.open("x") as stream:
                    json.dump(record, stream, sort_keys=True)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    if json.loads(target.read_text()) != record:
                        raise ValueError("lineage identity conflict")
                self._sync(folder)
                self._sync(self.root)
            finally:
                temporary.unlink(missing_ok=True)
            return {**record, "object_path": str(blob)}
        finally:
            incoming.unlink(missing_ok=True)

    def verify(self, digest: str) -> dict:
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("invalid SHA256")
        path = self.root / "objects" / digest[:2] / digest
        if path.is_symlink() or self._hash(path) != digest:
            raise ValueError("object hash mismatch")
        return {"verified": True, "sha256": digest, "bytes": path.stat().st_size}
