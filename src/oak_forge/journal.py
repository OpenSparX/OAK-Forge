"""Campaign notes: what an Agent decided, assumed, found or still needs answered.

A long task outlives the conversation that started it. Whatever the Agent held only in its
context is gone after a compaction or a new session, and the summary it writes for itself
is exactly as blind as it was. So reasoning that must survive is written here as short
notes with fixed fields, and the framework hands the open ones back verbatim: it stores and
returns them, it never rewrites or summarises them.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import time

from .runtime.kernel import atomic_json

KINDS = ("decision", "assumption", "finding", "question")
TEXT_LIMIT = 400


@contextmanager
def _writing(path):
    # Writers queue on their own lock, so a note can be added while the coordinator runs a
    # candidate. Readers take no lock: the file is replaced atomically, and a stage that may
    # only read the campaign must still be able to read its notes.
    with Path(path).with_suffix(".lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _load(path):
    path = Path(path)
    return json.loads(path.read_text())["notes"] if path.exists() else []


def read(path):
    """Every note in writing order. A note is open until a later note resolves it."""
    notes = _load(path)
    closed = {number: note["n"] for note in notes for number in note.get("resolves", [])}
    return [{**note, "open": note["n"] not in closed,
             **({"resolved_by": closed[note["n"]]} if note["n"] in closed else {})} for note in notes]


def relevant(path, candidate=None):
    """Open notes for one candidate, newest first: its own and the campaign-wide ones."""
    return [note for note in reversed(read(path))
            if note["open"] and note.get("candidate") in (None, candidate)]


def add(path, kind, text, *, actor, candidate=None, resolves=(), undefined=None):
    """Append one note. `undefined(text)` returns the coined terms the task does not define."""
    if kind not in KINDS:
        raise ValueError("note kind must be one of: " + ", ".join(KINDS))
    if not isinstance(text, str) or not text.strip() or len(text) > TEXT_LIMIT:
        raise ValueError("note text must be 1..%d characters; put detail in a file and name it" % TEXT_LIMIT)
    if not isinstance(actor, str) or not actor.strip():
        raise ValueError("note actor required")
    resolves = list(resolves or [])
    if any(type(number) is not int for number in resolves) or len(set(resolves)) != len(resolves):
        raise ValueError("resolves lists distinct note numbers")
    terms = undefined(text) if undefined else []
    if terms:
        raise ValueError("note uses undefined terms (%s): use the glossary or write TERM (meaning)" % ", ".join(terms))
    with _writing(path):
        notes = _load(path)
        closed = {number for note in notes for number in note.get("resolves", [])}
        known = {note["n"] for note in notes}
        for number in resolves:
            if number not in known or number in closed:
                raise ValueError("note %d does not exist or is already resolved" % number)
        note = {"n": len(notes) + 1, "at": time.time(), "actor": actor, "kind": kind, "text": text.strip(),
                **({"candidate": candidate} if candidate else {}), **({"resolves": resolves} if resolves else {})}
        atomic_json(Path(path), {"notes": notes + [note]})
    return note
