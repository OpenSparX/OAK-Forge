"""Coding discipline the framework checks mechanically.

Three habits of a coding Agent turn a failure into a number that looks normal, or a result
into text nobody else can review: swallowing errors, adding fallback paths nobody declared,
and writing in abbreviations it coined itself. Each check here is deliberately mechanical
(syntax trees, exit codes, a frozen glossary) so that passing it does not depend on anyone's
judgement, and each states what it cannot see.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from .runtime.kernel import atomic_json, child_process_options, digest

CATEGORY = "E_DISCIPLINE"
LANGUAGES = {".py": "python", ".sh": "shell", ".bash": "shell", ".c": "c", ".cc": "c", ".cpp": "c",
             ".cxx": "c", ".h": "c", ".hh": "c", ".hpp": "c"}
# A fallback that is meant to exist carries this marker on the flagged line or the line above.
MARK = re.compile(r"oak-fallback:\s*([A-Za-z0-9][A-Za-z0-9_.-]*)")
# The framework's own declared fallbacks: its source is reviewed by the same rules as a project's
# (scan --framework, and a test that keeps the count at zero violations).
FRAMEWORK_FALLBACKS = {
    "job-terminal-record": "the job runner turns any error into the job's recorded terminal state (failed, stale, "
                           "cancelled or timed out) instead of leaving the job running with nobody watching it",
    "cleanup-error-recorded": "stopping the owned child while handling another error must not replace that error; "
                              "the cleanup failure is written to the job record as cleanup_error"}
BROAD = {None, "Exception", "BaseException"}
EXITS = {"sys.exit", "exit", "quit", "os._exit", "os.abort"}
MAX_FILES = 2000
# Units and abbreviations any engineer reads without a glossary. Everything else that looks
# coined (digits, several capitals, camelCase, underscores) must be defined.
COMMON = {"ms", "us", "ns", "KB", "MB", "GB", "TB", "kB", "Hz", "kHz", "MHz", "GHz", "FPS", "QPS",
          "km", "cm", "mm", "kg", "pm", "vs",
          "CPU", "GPU", "NPU", "RAM", "SDK", "API", "IO", "OS", "ID", "JSON", "SHA256", "URL", "CLI"}
TOKEN = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_]*")
REPORT = ("changed", "expected", "unverified")
TEXT_LIMIT, LIST_LIMIT = 400, 10


# --- swallowed errors and undeclared fallbacks ------------------------------------

def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _caught(node):
    if node is None:
        return {None}
    if isinstance(node, ast.Tuple):
        return set().union(*[_caught(item) for item in node.elts]) if node.elts else set()
    return {node.id} if isinstance(node, ast.Name) else {node.attr} if isinstance(node, ast.Attribute) else {"?"}


def _inside(body):
    """Nodes of this block, not of functions or classes defined inside it."""
    stack = list(body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(node))


def _escapes(body):
    """Does every path through these statements leave by raising or exiting?

    V0.4 accepted a handler with a `raise` anywhere in it, so `if os.environ.get(...): raise` followed
    by a return of the reference passed review."""
    for node in body:
        if isinstance(node, ast.Raise) or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                                           and _dotted(node.value.func) in EXITS):
            return True
        if isinstance(node, (ast.Return, ast.Break, ast.Continue)):
            return False
        if isinstance(node, ast.If) and _escapes(node.body) and _escapes(node.orelse):
            return True
        if isinstance(node, (ast.With, ast.AsyncWith)) and _escapes(node.body):
            return True
        if isinstance(node, ast.Try):
            if node.finalbody and _escapes(node.finalbody):
                return True
            if (_escapes(node.body) or _escapes(node.orelse)) and all(_escapes(item.body) for item in node.handlers):
                return True
    return False


def _discards(body):
    return all(isinstance(item, (ast.Pass, ast.Continue))
               or (isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant)) for item in body)


def _defaults(body):
    """Only constants bound to names, or nothing: `x = None`, `ok = False`, `pass`."""
    return all(isinstance(item, (ast.Pass, ast.Continue))
               or (isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant))
               or (isinstance(item, ast.Assign) and isinstance(item.value, ast.Constant)
                   and all(isinstance(target, ast.Name) for target in item.targets)) for item in body)


def _returns(body):
    return any(isinstance(node, ast.Return) for node in _inside(body))


def _produces(body):
    """Can this block hand back the function's result (return or yield, not in a nested function)?"""
    return any(isinstance(node, (ast.Return, ast.Yield, ast.YieldFrom)) and getattr(node, "value", None) is not None
               for node in _inside(body))


def _parents(tree):
    found = {}
    for node in ast.walk(tree):
        for field, value in ast.iter_fields(node):
            if isinstance(value, list):
                for index, child in enumerate(value):
                    if isinstance(child, ast.AST):
                        found[child] = (node, field, index)
            elif isinstance(value, ast.AST):
                found[value] = (node, field, None)
    return found


def _then(node, parents):
    """Does everything that can run after this statement finishes normally end in a raise or exit?"""
    while node in parents:
        parent, field, index = parents[node]
        if index is None:
            return False
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module, ast.ClassDef, ast.Lambda)):
            return _escapes(getattr(parent, field)[index + 1:])
        rest = getattr(parent, field)[index + 1:]
        if _escapes(rest):
            return True
        if any(isinstance(item, (ast.Return, ast.Break)) for item in rest):
            return False
        node = parent
    return False


def _results(body):
    """Calls whose result this block hands on: {(target, function)}, target None for a return."""
    found = set()
    for item in _inside(body):
        if isinstance(item, ast.Return) and isinstance(item.value, ast.Call):
            found.add((None, _dotted(item.value.func)))
        elif isinstance(item, ast.Assign) and isinstance(item.value, ast.Call):
            for target in item.targets:
                if isinstance(target, ast.Name):
                    found.add((target.id, _dotted(item.value.func)))
    return found


def _substitute(handler, try_node):
    """A handler that hands on another function's result in place of the call that failed: the try block
    returns (or binds to a name) one call's result and the handler returns (or binds to that name) a
    different call's result."""
    tried, given = _results(try_node.body), _results(handler.body)
    return any(target == other and function != tried_function
               for target, function in given for other, tried_function in tried) and not any(
        (target, function) in tried for target, function in given)


def _aliases(tree):
    """Local names of imported modules and symbols: {local name: dotted origin}, and star-imported modules."""
    names, stars = {}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.asname:
                    names[item.asname] = item.name
                else:
                    names[item.name.split(".")[0]] = item.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for item in node.names:
                if item.name == "*":
                    stars.add(node.module)
                else:
                    names[item.asname or item.name] = node.module + "." + item.name
    return names, stars


def _origin(node, names):
    """The dotted name an expression refers to, with import aliases undone; getattr with a constant name
    and importlib.import_module / __import__ with a constant module are followed."""
    parts = []
    while True:
        if isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        elif (isinstance(node, ast.Call) and _dotted(node.func) == "getattr" and len(node.args) >= 2
              and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)):
            parts.append(node.args[1].value)
            node = node.args[0]
        elif (isinstance(node, ast.Call) and _dotted(node.func) in {"importlib.import_module", "import_module", "__import__"}
              and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            parts.append(node.args[0].value)
            break
        elif isinstance(node, ast.Name):
            parts.append(names.get(node.id, node.id))
            break
        else:
            return None
    return ".".join(reversed(parts))


def _refers(origin, references):
    return any(origin == item or origin.startswith(item + ".")
               or (item.endswith(".*") and (origin == item[:-2] or origin.startswith(item[:-1])))
               for item in references) if origin else False


def _python(text, gates=(), references=()):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError) as error:
        # A file this interpreter cannot parse cannot be shown to be clean.
        return [(getattr(error, "lineno", None) or 1, "unparseable")]
    found, parents = [], _parents(tree)
    names, stars = _aliases(tree) if references else ({}, set())
    for module in stars:
        if any(item.split(".")[0] == module.split(".")[0] for item in references):
            found.append((next(node.lineno for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                               and node.module == module), "reference_use"))
    for node in ast.walk(tree):
        if references and isinstance(node, (ast.Attribute, ast.Name, ast.Call)) and not isinstance(
                parents.get(node, (None,))[0], ast.Attribute):
            # The outermost expression of a chain: reference.f, ref_alias, getattr(reference, "f").
            if isinstance(getattr(node, "ctx", ast.Load()), ast.Load) and _refers(_origin(node, names), references):
                found.append((node.lineno, "reference_use"))
        if isinstance(node, ast.ExceptHandler):
            # A broad handler hides every error, a typo as much as a launch failure: it must leave by
            # raising or exiting on every path. A narrow handler names the error it expects and is reported
            # (see narrow_handlers), not refused: in the V0.4 study 8 of 60 valid agent kernels caught
            # RuntimeError around a zero-copy t.view() and took another layout path into the same kernel,
            # which no rule about handlers can tell from a fallback. A fallback to the reference is refused
            # by reference_symbols, whatever the control flow; one to hand-written math, by a runtime probe.
            if _caught(node.type) & BROAD and not _escapes(node.body):
                found.append((node.lineno, "swallowed_exception"))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                call = item.context_expr
                if (isinstance(call, ast.Call) and _dotted(call.func) in {"suppress", "contextlib.suppress"}
                        and any(_caught(arg) & BROAD for arg in call.args)):
                    found.append((node.lineno, "swallowed_exception"))
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            # A command whose exit status is neither checked nor kept.
            name = _dotted(node.value.func)
            checked = any(key.arg == "check" and isinstance(key.value, ast.Constant) and key.value.value is True
                          for key in node.value.keywords)
            if name in {"os.system", "subprocess.call"} or (name == "subprocess.run" and not checked):
                found.append((node.lineno, "ignored_exit_status"))
        # A gate's measurement written down as a literal: the gate exists and can never fail.
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (isinstance(key, ast.Constant) and key.value in gates and isinstance(value, ast.Constant)
                        and type(value.value) in (bool, int, float)):
                    found.append((key.lineno, "constant_gate_value"))
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and type(node.value.value) in (bool, int, float):
            for target in node.targets:
                if (isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)
                        and target.slice.value in gates):
                    found.append((node.lineno, "constant_gate_value"))
    return found


def _shell(text, gates=()):
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        code = re.split(r"(?:^|\s)#", line, maxsplit=1)[0]
        if re.search(r"\|\|\s*(?:true|:)(?=\s|;|\)|$)", code):
            found.append((number, "ignored_exit_status"))
        if re.search(r"(?:^|[;&|\s])set\s+(?:\+e\b|\+o\s+errexit\b)", code):
            found.append((number, "errors_disabled"))
    return found


def _c(text, gates=()):
    found = []
    for match in re.finditer(r"catch\s*\(\s*\.\.\.\s*\)\s*\{", text):
        depth, end = 1, match.end()
        while end < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            end += 1
        if not re.search(r"\b(?:throw|abort|exit|_exit|quick_exit|terminate)\b", text[match.end():end]):
            found.append((text.count("\n", 0, match.start()) + 1, "swallowed_exception"))
    return found


SCANNERS = {"python": _python, "shell": _shell, "c": _c}


def narrow_handlers(text):
    """Narrow handlers that do not leave by raising: [(line, kind)], reported with a review, never refused.

    kind: "substitutes" (the handler returns or binds another call's result in place of the one that
    failed), "carries_on" (it goes on to code that stands in for a result the try block would have
    returned), "probe" (the try block could not have produced the result, or what follows ends in a raise).
    """
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    parents, found = _parents(tree), []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and not _caught(node.type) & BROAD and not _escapes(node.body):
            try_node = parents.get(node, (None,))[0]
            if not isinstance(try_node, ast.Try):
                continue
            if _substitute(node, try_node):
                kind = "substitutes"
            elif not _returns(node.body) and _produces(try_node.body) and not _then(try_node, parents):
                kind = "carries_on"
            else:
                kind = "probe"
            found.append((node.lineno, kind))
    return found


def language(path):
    return LANGUAGES.get(Path(path).suffix.lower())


def scan(path, label=None, gates=(), references=(), notes=None):
    """Findings in one source file: [{file, line, rule, code[, fallback]}]. With a `notes` list, allowed
    patterns worth a reader's eye (narrow error probes) are appended to it."""
    path, label = Path(path), label or str(path)
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return [{"file": label, "line": 0, "rule": "unreadable", "code": ""}]
    lines = text.splitlines()
    findings = []
    kind = language(path)
    found = _python(text, gates, references) if kind == "python" else SCANNERS[kind](text, gates)
    marked = lambda number: MARK.search(lines[number - 1] if 0 < number <= len(lines) else "") or \
        MARK.search(lines[number - 2] if number >= 2 else "")
    for number, handled in (narrow_handlers(text) if kind == "python" else []):
        if marked(number):
            # A narrow handler its author marked as a fallback is listed with the declared fallbacks (or is
            # an undeclared one), as in V0.4; an unmarked one is a note.
            found.append((number, "narrow_handler"))
        elif notes is not None:
            notes.append({"file": label, "line": number, "note": "narrow_handler", "kind": handled,
                          "code": (lines[number - 1] if 0 < number <= len(lines) else "").strip()[:160]})
    for number, rule in sorted(set(found)):
        here = lines[number - 1] if 0 < number <= len(lines) else ""
        above = lines[number - 2] if number >= 2 else ""
        mark = MARK.search(here) or MARK.search(above)
        findings.append({"file": label, "line": number, "rule": rule, "code": here.strip()[:160],
                         **({"fallback": mark.group(1)} if mark and rule != "unparseable" else {})})
    return findings


def collect(paths):
    """Source files among these paths; a directory contributes the source files under it."""
    files = []
    for path in paths:
        path = Path(path)
        found = sorted(item for item in path.rglob("*") if item.is_file()) if path.is_dir() else [path]
        files += [item for item in found if language(item)]
    unique = list(dict.fromkeys(files))
    if len(unique) > MAX_FILES:
        raise ValueError("more than %d source files to review; list the changed ones" % MAX_FILES)
    return unique


def local_imports(path):
    """Python files a source file imports from its own directory or package: `import helper`,
    `from helper import f`, `from . import helper`, `from .helper import f`, and
    importlib.import_module / __import__ with a constant name. Installed packages are not followed."""
    path = Path(path)
    try:
        tree = ast.parse(path.read_text(errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return []
    here, found = path.resolve().parent, []

    def resolve(base, dotted):
        target = base.joinpath(*dotted.split(".")) if dotted else base
        for candidate in (target.with_suffix(".py") if dotted else None, target / "__init__.py"):
            if candidate is not None and candidate.is_file():
                found.append(candidate.resolve())
                return True
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                resolve(here, item.name)
        elif isinstance(node, ast.ImportFrom):
            base = here
            for _ in range(max(0, node.level - 1)):
                base = base.parent
            if node.module:
                resolve(base, node.module)
            for item in node.names:
                if item.name != "*":
                    resolve(base, ((node.module + ".") if node.module else "") + item.name)
        elif (isinstance(node, ast.Call) and _dotted(node.func) in {"importlib.import_module", "import_module", "__import__"}
              and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            resolve(here, node.args[0].value)
    return list(dict.fromkeys(item for item in found if item != path.resolve()))


def follow(paths, skip=()):
    """These source files plus the local Python modules they import, transitively. `skip` holds the
    SHA256 of files not to follow into (the campaign's frozen inputs, such as the task's own reference)."""
    queue, seen, followed = [Path(item).resolve() for item in paths], set(), []
    while queue:
        path = queue.pop(0)
        if path in seen:
            continue
        seen.add(path)
        if language(path) != "python":
            continue
        for item in local_imports(path):
            if item in seen or item in queue:
                continue
            try:
                frozen = digest(item) in skip
            except OSError:
                frozen = False
            if not frozen:
                queue.append(item)
                followed.append(item)
        if len(seen) > MAX_FILES:
            raise ValueError("more than %d source files to review; list the changed ones" % MAX_FILES)
    return followed


def review(paths, fallbacks, root=None, gates=(), references=(), imports=False, skip=()):
    """Scan source files. A finding is a violation unless it is marked with a declared fallback.

    What this proves is narrow and stated as such: none of the reviewed files contains one of the
    listed constructs unmarked. With `imports`, the local modules the listed files import are reviewed
    too (listed under `followed`); installed packages and frozen inputs are not. `references` names the
    task's reference implementation (`module.function`, or `module.*`): any use of it in a reviewed file
    is a violation, whatever the control flow around it. Fallbacks that are plain computation (an `if`
    that switches to hand-written PyTorch math) are invisible to any syntactic review; a runtime probe
    in the measuring tool sees them (oak_forge.probes).
    """
    root = Path(root).resolve() if root else None
    violations, declared, files, hashes, notes = [], [], [], {}, []
    listed = collect(paths)
    followed = follow(listed, skip) if imports else []
    for path in listed + [item for item in followed if item not in listed]:
        resolved = path.resolve()
        label = str(resolved.relative_to(root)) if root and resolved.is_relative_to(root) else str(resolved)
        files.append(label)
        if resolved.is_file():
            hashes[label] = digest(resolved)  # which bytes were reviewed
        for finding in scan(resolved, label, gates, references, notes):
            name = finding.get("fallback")
            if name is None:
                violations.append(finding)
            elif name not in fallbacks:
                violations.append({**finding, "rule": "undeclared_fallback"})
            else:
                declared.append(finding)
    return {"files": files, "sha256": hashes, "violations": violations, "fallbacks": declared,
            **({"followed": [str(item.relative_to(root)) if root and item.is_relative_to(root) else str(item)
                             for item in followed]} if followed else {}),
            **({"notes": notes} if notes else {})}


# --- undefined terms --------------------------------------------------------------

def opaque(token):
    """Does this token look coined rather than like a word: W4PC, KV, RoPE, top_k, v2, Swf."""
    return (any(c.isdigit() for c in token) or "_" in token or sum(c.isupper() for c in token) >= 2
            or any(a.islower() and b.isupper() for a, b in zip(token, token[1:]))
            # No vowel at all: it cannot be read aloud, so it is an abbreviation, not a word.
            or (len(token) >= 2 and not set(token.lower()) & set("aeiouy")))


def words(values):
    """Tokens of names the task itself already uses, which a reader of the task has seen."""
    found = set()
    for value in values:
        if isinstance(value, str):
            found.update(TOKEN.findall(value))
    return found


def undefined_terms(text, glossary, known=()):
    """Coined-looking tokens in a text that are neither in the glossary nor defined in place.

    `TERM (what it means)` defines a term where it is first used; `name(argument)` without
    the space is a call, not a definition. The test is a spelling heuristic, not a
    dictionary: an invented word that looks ordinary is not caught.
    """
    allowed = COMMON | words(glossary) | set(known)
    inline = {match.group(1) for match in re.finditer(r"([A-Za-z][A-Za-z0-9_]*)(?:\s+\(|\s*（)", text)}
    found = []
    for token in TOKEN.findall(text):
        if opaque(token) and token not in allowed and token not in inline and token not in found:
            found.append(token)
    return found


def report_violations(report, glossary, known=()):
    """The change report has fixed fields, short enough to read and free of undefined terms."""
    if not isinstance(report, dict):
        return [{"rule": "report_missing", "detail": "implementation.json needs report {changed, expected, unverified}"}]
    violations = []
    for field in REPORT:
        value = report.get(field)
        items = value if field == "unverified" else [value]
        if (not isinstance(items, list) or len(items) > LIST_LIMIT
                or any(not isinstance(item, str) or not item.strip() or len(item) > TEXT_LIMIT for item in items)):
            violations.append({"rule": "report_field", "field": field,
                               "detail": "at most %d characters%s" % (TEXT_LIMIT, ", a list of at most %d items"
                                                                      % LIST_LIMIT if field == "unverified" else "")})
        elif glossary is not None:
            terms = [term for item in items for term in undefined_terms(item, glossary, known)]
            if terms:
                violations.append({"rule": "undefined_term", "field": field, "terms": list(dict.fromkeys(terms))})
    return violations


def gate_names(task):
    """Names of the task's acceptance gates, for spotting measurements written as constants."""
    acceptance = task.get("acceptance") if isinstance(task, dict) else None
    gates = acceptance.get("gates") if isinstance(acceptance, dict) else None
    return set(gates) if isinstance(gates, dict) else set()


# --- the implement gate -----------------------------------------------------------

def config_issues(config):
    """Validate task.json discipline."""
    text = lambda value: isinstance(value, str) and bool(value.strip())
    mapping = lambda value: isinstance(value, dict) and all(text(k) and text(v) for k, v in value.items())
    if not isinstance(config, dict) or set(config) - {"fallbacks", "glossary", "report", "require_submission_sources",
                                                      "reference_symbols"}:
        return ["discipline takes fallbacks, glossary, report, require_submission_sources and reference_symbols"]
    issues = []
    if not mapping(config.get("fallbacks", {})) or any(not MARK.fullmatch("oak-fallback: " + name)
                                                       for name in config.get("fallbacks", {})):
        issues.append("discipline.fallbacks maps a fallback id to why it is allowed")
    if "glossary" in config and not mapping(config["glossary"]):
        issues.append("discipline.glossary maps a term to its definition")
    if "require_submission_sources" in config and type(config["require_submission_sources"]) is not bool:
        issues.append("discipline.require_submission_sources must be true or false")
    symbols = config.get("reference_symbols", [])
    if (not isinstance(symbols, list) or any(not isinstance(item, str)
                                             or not re.fullmatch(r"[A-Za-z_][\w]*(\.[A-Za-z_][\w]*)*(\.\*)?", item)
                                             for item in symbols)):
        issues.append("discipline.reference_symbols lists dotted names of the reference implementation "
                      "(module.function, or module.* for all of a module) that candidate code must not use")
    if type(config.get("report", True)) is not bool:
        issues.append("discipline.report must be a boolean")
    return issues


def inspect(task, implementation, workspace, sources=(), known=(), skip=()):
    """Judge what the implement stage published: its source files and its change report."""
    config, workspace = task["discipline"], Path(workspace).resolve()
    violations, paths = [], [Path(item) for item in sources]
    listed = implementation.get("sources") if isinstance(implementation, dict) else None
    if not isinstance(listed, list) or any(not isinstance(item, str) or not item for item in listed):
        # An empty list is a statement ("this change has no source"); a missing one is silence.
        violations.append({"rule": "sources_undeclared",
                           "detail": "implementation.json needs sources: workspace-relative files or directories"})
        listed = []
    for item in listed:
        path = (workspace / item).resolve()
        if not path.is_relative_to(workspace) or not path.exists():
            violations.append({"rule": "source_missing", "file": item})
        else:
            paths.append(path)
    try:
        reviewed = review(paths, config.get("fallbacks", {}), workspace, gate_names(task),
                          references=config.get("reference_symbols", ()), imports=True, skip=skip)
    except ValueError as error:
        reviewed = {"files": [], "sha256": {}, "fallbacks": [],
                    "violations": [{"rule": "too_many_sources", "detail": str(error)}]}
    violations += reviewed["violations"]
    report = implementation.get("report") if isinstance(implementation, dict) else None
    written = report_violations(report, config.get("glossary"), known) if config.get("report", True) else []
    violations += written
    # Only a well-formed report is repeated in the feedback and from there in the digest.
    readable = config.get("report", True) and not any(item["rule"] != "undefined_term" for item in written)
    return {"passed": not violations, "category": None if not violations else CATEGORY,
            "violations": violations, "fallbacks": reviewed["fallbacks"], "files": reviewed["files"],
            "reviewed_sha256": reviewed["sha256"],
            **({key: reviewed[key] for key in ("followed", "notes") if key in reviewed}),
            **({"report": {field: report[field] for field in REPORT}} if readable else {}),
            "reason": "source and report discipline; says nothing about whether the change is correct"}


# --- negative test ----------------------------------------------------------------

def canary(argv, result, phase, scratch=None, expect=None):
    """Run a tool on an input its project broke on purpose. It must refuse.

    Refusing means a non-zero exit, and the declared words on stderr when the project named
    them, so that an unrelated crash is not mistaken for the right refusal. A tool that
    exits zero here turns failures into results, and nothing it measures can be trusted.
    """
    result = Path(result)
    if scratch:
        Path(scratch).mkdir(parents=True, exist_ok=True)
    log = result.with_name(result.stem + ".stderr")
    # Inside a registered job the tool gets the verified device leases, exactly as the Worker
    # SDK passes them on; called directly there is no lease to pass.
    leases = child_process_options() if os.environ.get("NPU_RUNTIME_LEASE_NONCE") else {}
    with log.open("wb") as stderr:
        code = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=stderr, **leases).returncode
    tail = log.read_bytes()[-4000:].decode(errors="replace")
    said = expect is None or expect in log.read_bytes().decode(errors="replace")
    refused = code != 0 and said
    atomic_json(result, {"schema_version": 1, "phase": phase, "argv": argv, "exit_code": code,
                         "refused": refused, **({"expect": expect, "expected_message_seen": said} if expect else {}),
                         "stderr_tail": tail})
    return refused


def main():
    parser = argparse.ArgumentParser(prog="oak_forge.discipline")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("scan", help="review source files the way the framework will")
    check.add_argument("paths", nargs="+")
    check.add_argument("--task", type=Path, help="task.json, for its declared fallbacks")
    check.add_argument("--framework", action="store_true", help="use the framework's own declared fallbacks")
    run = commands.add_parser("canary")
    run.add_argument("--phase", required=True)
    run.add_argument("--result", type=Path, required=True)
    run.add_argument("--scratch", type=Path)
    run.add_argument("--expect")
    run.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command == "scan":
        task = json.loads(args.task.read_text()) if args.task else {}
        config = task.get("discipline", {})
        fallbacks = {**config.get("fallbacks", {}), **(FRAMEWORK_FALLBACKS if args.framework else {})}
        value = review(args.paths, fallbacks, os.getcwd(), gate_names(task))
        print(json.dumps(value, indent=2, ensure_ascii=False))
        raise SystemExit(1 if value["violations"] else 0)
    argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
    if not argv:
        parser.error("canary needs the tool command after --")
    refused = canary(argv, args.result, args.phase, args.scratch, args.expect)
    print(json.dumps({"phase": args.phase, "refused": refused}))
    if not refused:
        print("the tool accepted a deliberately broken input", file=sys.stderr)
    raise SystemExit(0 if refused else 1)


if __name__ == "__main__":
    main()
