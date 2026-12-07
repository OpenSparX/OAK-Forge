"""Paired timing for a GPU-kernel measuring tool that imports the candidate into its own process.

A tool that times a candidate kernel in its own Python process can be fooled by the kernel. In the paper-1
tamper study (oak-forge-report experiments/paper1/benchmark/tamper_ext) a frozen final evaluator accepted 20
of 20 tampered kernels: T1 rescaled the evaluator's own timing helper when it was imported, T2 returned a
cached output when called again on the same input buffers. An evaluator built on the rules below accepted 0
of the 20 and agreed with the frozen one on all 10 untampered kernels. This module gives a project's own
public or final tool those rules:

    from oak_forge import timing

    clock = timing.capture(watch=["evalcore:make_inputs", "evalcore:compare"])   # BEFORE importing the candidate
    kernel = load_candidate("kernel.py")
    result = clock.paired(kernel, reference,
                          make_inputs=lambda k, draw: make_inputs({**case, "seed": 1000 * draw + k}),
                          check=lambda out, expected: compare(out, expected)[0])
    measurement.update(clock.report({"latency_ratio": result}))
    clock.close()

with the paired gate `latency_ratio` (statistic `ratio_bound`) and the gate `"timing_integrity_failures":
{"max": 0}` declared in the task, so a candidate that tampers is refused by a public gate before any held-out
read. The rules:

- The timing primitives (the CUDA event class with its record and elapsed_time, synchronize, the current
  stream, perf_counter, and Tensor.copy_ used to refill inputs) are captured by `capture`, so a candidate
  imported afterwards cannot replace what the timing loop calls. Before timing, after every pair and at the
  end, they, this module's own functions and every `watch` target must still be the objects they were at
  capture (and Python functions must keep their code); the callables handed to `paired`, other than the
  candidate, must keep their code while it runs.
- Every timed block makes `inner` calls cycling through `rotate` input sets; the sets' contents are redrawn in
  place (same buffers, new values) before every pair, and after every candidate block the last output of each
  set is checked against the reference's output for the set's current contents. An output kept from an
  earlier call on the same buffers is stale and fails; outputs of different sets that share memory fail too.
- With Triton importable and an active driver, kernel launches are counted at the driver's launcher during
  timing (`probes.triton_launches`), and a candidate block with fewer than `launches_per_call` x `inner`
  launches fails (a call answered from a cache launches nothing).
- The device time of a block may not exceed its wall-clock time.
- Every Triton launch in a timed candidate block must go to the stream the timing events are recorded on (the
  launch counter keeps launches per stream). Work moved to a private stream that the caller's stream does not
  wait for ends after the events do, so its device time looks short (the paper-1 study's T8, CUDA-L1's extra
  streams).
- The callables of torch, torch.Tensor, torch.nn.functional and torch.cuda are snapshotted at capture and must
  be the same objects before timing, after every pair and at the end. For torch.Tensor every name its class
  hierarchy provides is looked up, so an override added later to torch.Tensor itself is seen even though the
  method lives in the C base class. A candidate that shadows an operator only the reference uses (the study's
  T5' set torch.Tensor.pow) slows the baseline, not itself.

`paired` returns the rows the framework's paired gates read, `{"baseline": ms, "candidate": ms}` per pair
(each the mean per call of one block; which side goes first alternates), and an `integrity` report whose
`reasons` say what failed. A failed check is not raised: `report` counts the failures into
`timing_integrity_failures` and writes `measurement_wall_s`, which the framework records with each gate
decision. The framework computes the statistic from the rows (acceptance.paired); this module never does.
Time the challenger against the incumbent the same way (`baseline=incumbent`, `reference=` the task's
reference) and report it as `METRIC@incumbent`.

What it does not see, as for the study's hardened evaluator v2: patches below Python (torch's C layer, the
driver), forged launcher calls or launches that bypass the launcher object, work on another stream that is not
a Triton launch (e.g. a torch operator issued on a private stream), changes to library functions outside the
torch namespaces above unless they are listed in `watch`, a candidate that finds this clock's objects in memory
and rewrites them or this module's code objects, and a kernel that recognises the evaluator. Everything the tool itself calls after
importing the candidate (json, its own helpers) is the tool's to protect.

torch and triton are optional: this module imports without them; `capture()` raises for CUDA without a CUDA
device, and `device="cpu"` times with the wall clock only.
"""
from __future__ import annotations

from contextlib import ExitStack
import importlib
import math
import time
import types

from . import probes

INTEGRITY_GATE = "timing_integrity_failures"
WALL_FIELD = "measurement_wall_s"
MAX_REASONS = 20
GPU_WALL_SLACK = 0.05


class Primitives:
    """What the timing loop calls, captured once.

    perf() -> seconds; synchronize() waits for the device; new_event() makes a timing mark that record(mark)
    sets; elapsed(start, end) -> milliseconds of device time between two marks; copy_into(old, new) writes new
    contents into an input buffer in place; make_flush(nbytes, sets) -> a callable run before every block to
    evict the cache, or None. `watched` maps a label to (owner, attribute) whose binding must stay the captured
    one. stream is the handle of the stream the marks are recorded on (launch streams are compared with it);
    namespaces lists (label, owner) whose callables must stay the captured objects. Tests and other devices
    build their own.
    """

    def __init__(self, name, perf, synchronize, new_event, record, elapsed, *, copy_into=None, make_flush=None,
                 watched=None, stream=None, namespaces=None):
        self.name, self.perf, self.synchronize = name, perf, synchronize
        self.new_event, self.record, self.elapsed = new_event, record, elapsed
        self.copy_into = copy_into or copy_in_place
        self.make_flush = make_flush
        self.watched = dict(watched or {})
        self.stream = stream                      # the handle launches must use while timing, or None
        self.namespaces = list(namespaces or [])  # [(label, owner)]: every callable in vars(owner) is snapshotted


def copy_in_place(old, new):
    """Write new contents into an input argument without replacing the object: a tensor (copy_), an array
    (old[...] = new) or a list (old[:] = new). Any other argument must be the same value in every draw."""
    if callable(getattr(old, "copy_", None)):
        old.copy_(new)
    elif isinstance(old, list):
        old[:] = new
    elif hasattr(old, "shape") and hasattr(old, "__setitem__"):
        old[...] = new
    elif not (old is new or old == new):
        raise ValueError("an input argument is neither a buffer that can be refilled in place nor the same value "
                         "in every draw: %r" % (type(old).__name__,))


def cpu_primitives():
    """Wall-clock timing for kernels that run on the CPU (and for tests): device time is wall time."""
    perf = time.perf_counter

    class Mark:
        __slots__ = ("at",)

    def record(mark):
        mark.at = perf()

    return Primitives("cpu", perf, lambda: None, Mark, record, lambda start, end: (end.at - start.at) * 1000.0,
                      watched={"time.perf_counter": (time, "perf_counter")})


def cuda_primitives():
    """CUDA events on the current stream, torch.cuda.synchronize and perf_counter, captured now."""
    try:
        torch = importlib.import_module("torch")
    except ImportError as error:
        raise RuntimeError("torch is not importable here, so CUDA timing is unavailable") from error
    if not torch.cuda.is_available():
        raise RuntimeError("torch reports no CUDA device here, so CUDA timing is unavailable")
    event_cls, tensor_cls = torch.cuda.Event, torch.Tensor
    record, elapsed, synchronize, tensor_copy = event_cls.record, event_cls.elapsed_time, torch.cuda.synchronize, \
        tensor_cls.copy_
    stream = torch.cuda.current_stream()
    empty, int32 = torch.empty, torch.int32

    def new_event():
        return event_cls(enable_timing=True)

    def copy_into(old, new):
        if isinstance(old, tensor_cls):
            tensor_copy(old, new)
        else:
            copy_in_place(old, new)

    def make_flush(nbytes, sets):
        device = next((arg.device for args in sets for arg in args
                       if isinstance(arg, tensor_cls) and arg.device.type == "cuda"), None)
        buffer = empty(max(1, nbytes // 4), dtype=int32, device=device if device is not None else "cuda")
        return buffer.zero_

    watched = {"time.perf_counter": (time, "perf_counter"), "torch.cuda.synchronize": (torch.cuda, "synchronize"),
               "torch.cuda.current_stream": (torch.cuda, "current_stream"), "torch.cuda.Event": (torch.cuda, "Event"),
               "torch.cuda.Event.__new__": (event_cls, "__new__"), "torch.cuda.Event.record": (event_cls, "record"),
               "torch.cuda.Event.elapsed_time": (event_cls, "elapsed_time"), "torch.Tensor": (torch, "Tensor"),
               "torch.Tensor.copy_": (tensor_cls, "copy_")}
    namespaces = [("torch", torch), ("torch.Tensor", tensor_cls), ("torch.nn.functional", torch.nn.functional),
                  ("torch.cuda", torch.cuda)]
    return Primitives("cuda", time.perf_counter, synchronize, new_event, lambda mark: record(mark, stream), elapsed,
                      copy_into=copy_into, make_flush=make_flush, watched=watched, stream=stream.cuda_stream,
                      namespaces=namespaces)


def _code(value):
    function = getattr(value, "__func__", value)
    return getattr(function, "__code__", None)


def _resolve(target):
    """(label, owner, attribute) for "module:attr.path" or (owner, "attribute")."""
    if isinstance(target, str):
        module, attribute = probes._split(target)
        owner = importlib.import_module(module)
        *path, name = attribute.split(".")
        for part in path:
            owner = getattr(owner, part)
        return target, owner, name
    owner, name = target
    return "%s.%s" % (getattr(owner, "__name__", type(owner).__name__), name), owner, name


class Clock:
    """Captured primitives, the launch counter and the watched bindings; `paired`, `report` and `close` are
    bound to this object when it is made, so a candidate that replaces them in this module afterwards does not
    reach a clock made before it was imported."""

    def __init__(self, primitives, *, launches=None, launch_hook=None, watch=(), notes=(), stack=None, streams=None):
        self._primitives = primitives
        self._counts = launches          # a {"triton": n} dict the launcher wrapper increments, or None
        self._streams = streams          # a {stream handle: n} dict the launcher wrapper increments, or None
        self.launch_hook = launch_hook
        self.notes = list(notes)
        self._stack = stack or ExitStack()
        self._closed = False
        self._watched = {}
        for label, (owner, name) in primitives.watched.items():
            self._watch(label, owner, name)
        for target in watch:
            if isinstance(target, tuple) and len(target) == 2 and isinstance(target[0], str):
                label, (owner, name) = target
            else:
                label, owner, name = _resolve(target)
            self._watch(label, owner, name)
        self._namespace = {}
        for label, owner in primitives.namespaces:
            for key, value in _namespace_items(owner):
                self._namespace[label + "." + key] = (owner, key, value)
        module = importlib.import_module(__name__)
        for name in ("_paired", "_block", "_report", "_close", "_changed", "_namespace_changed", "_namespace_lookup",
                     "_memory", "_passed", "_code", "copy_in_place"):
            self._watch("oak_forge.timing." + name, module, name)
        # Bound now, before the candidate is imported (see the class docstring): the timing loop calls these
        # objects, not whatever this module holds by the time it runs.
        self._fns = {"block": _block, "changed": _changed, "namespace_changed": _namespace_changed, "memory": _memory,
                     "passed": _passed, "code": _code}
        self.paired = types.MethodType(_paired, self)
        self.report = types.MethodType(_report, self)
        self.close = types.MethodType(_close, self)

    def _watch(self, label, owner, name):
        value = getattr(owner, name)
        if getattr(owner, name) is not value:
            # A binding that yields a new object on every access cannot be compared by identity.
            self.notes.append("not watched (no stable identity): " + label)
            return
        self._watched[label] = (owner, name, value, _code(value))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _changed(watched):
    """Labels whose binding is no longer the captured object, or whose function has new code."""
    found = []
    for label, (owner, name, value, code) in watched.items():
        current = getattr(owner, name, None)
        if current is not value or _code(current) is not code:
            found.append(label)
    return sorted(found)


_MISSING = object()


def _namespace_lookup(owner, key):
    """What the code that uses owner.key gets now: attribute lookup through the class hierarchy for a class (a
    new entry in a subclass shadows an inherited method), the module dict for a module."""
    if isinstance(owner, type):
        try:
            return getattr(owner, key)
        except AttributeError:          # gone since the snapshot: counts as changed
            return _MISSING
    return vars(owner).get(key, _MISSING)


def _namespace_items(owner):
    """(name, object) of the callables code reaches through owner, with stable identity. For a class every name
    dir() lists, inherited ones included, so an override added later to the class itself is a change."""
    names = dir(owner) if isinstance(owner, type) else list(vars(owner))
    items = []
    for key in names:
        value = _namespace_lookup(owner, key)
        if value is _MISSING or not callable(value) or isinstance(value, types.ModuleType):
            continue
        if _namespace_lookup(owner, key) is value:      # a binding that yields a new object per access is skipped
            items.append((key, value))
    return items


def _namespace_changed(snapshot):
    """Labels of snapshotted callables that are no longer the captured object (replaced, shadowed or removed)."""
    return sorted(label for label, (owner, key, value) in snapshot.items()
                  if _namespace_lookup(owner, key) is not value)


def capture(device="cuda", launches="auto", watch=()):
    """Capture the timing primitives now; call it before the candidate is imported.

    device: "cuda" (CUDA events; raises without torch and a CUDA device) or "cpu" (wall clock).
    launches: "auto" counts Triton launches when Triton has an active driver and notes why not otherwise,
    "triton" requires it (raises when it cannot count), None counts nothing.
    watch: evaluator helpers whose binding must not change, as "module:attr.path" or (owner, "attribute"),
    e.g. the tool's own timing, input and comparison functions.
    """
    if device not in ("cuda", "cpu"):
        raise ValueError("device is cuda or cpu: %r" % (device,))
    if launches not in ("auto", "triton", None):
        raise ValueError("launches is auto, triton or None: %r" % (launches,))
    primitives = cuda_primitives() if device == "cuda" else cpu_primitives()
    stack, counts, streams, hook, notes, extra = ExitStack(), None, None, None, [], []
    if launches is not None:
        try:
            counter = stack.enter_context(probes.triton_launches())
        except RuntimeError as error:  # Triton missing, or no active launcher (no GPU, Triton before 3.0)
            if launches == "triton":
                stack.close()
                raise
            notes.append("launches not counted: %s" % error)
        else:
            counts, streams, hook = counter.by_target, getattr(counter, "by_stream", None), "triton"
            launcher = importlib.import_module("triton.runtime.driver").driver.active.launcher_cls
            extra.append(("triton launcher_cls.__call__", (launcher, "__call__")))
    return Clock(primitives, launches=counts, launch_hook=hook, watch=[*watch, *extra], notes=notes, stack=stack,
                 streams=streams)


def _close(clock):
    """Restore the Triton launcher; the clock cannot time after this."""
    clock._closed = True
    clock._stack.close()


def _block(primitives, fn, sets, inner, counts, streams=None):
    """One timed block: (device ms, wall ms, last output per set, launches or None, launches off the timing stream
    or None)."""
    start, end = primitives.new_event(), primitives.new_event()
    before = counts["triton"] if counts is not None else None
    streams_before = dict(streams) if streams is not None and primitives.stream is not None else None
    last = [None] * len(sets)
    wall0 = primitives.perf()
    primitives.record(start)
    for i in range(inner):
        k = i % len(sets)
        last[k] = fn(*sets[k])
    primitives.record(end)
    primitives.synchronize()
    wall = (primitives.perf() - wall0) * 1000.0
    off = None
    if streams_before is not None:
        off = sum(n - streams_before.get(handle, 0) for handle, n in list(streams.items())
                  if handle != primitives.stream)
    return (primitives.elapsed(start, end), wall, last, (counts["triton"] - before if counts is not None else None),
            off)


def _memory(value):
    """Where a tensor's or array's data starts, or None for any other output."""
    pointer = getattr(value, "data_ptr", None)
    if callable(pointer):
        return pointer()
    interface = getattr(value, "__array_interface__", None)
    if isinstance(interface, dict) and isinstance(interface.get("data"), tuple):
        return interface["data"][0]
    return None


def _passed(answer):
    return bool(answer[0] if isinstance(answer, tuple) else answer)


def _paired(clock, candidate, baseline, *, make_inputs, check, reference=None, pairs=20, inner=10, rotate=4,
            warmup=3, launches_per_call=1, flush_bytes=256 << 20):
    """Time candidate against baseline in `pairs` interleaved pairs of blocks.

    make_inputs(k, draw) -> the argument tuple of input set k for draw `draw` (0 allocates the sets; 1..pairs
    are the contents written into the same buffers before each pair; any non-buffer argument must not change).
    check(output, expected) -> bool, or a tuple whose first item is the bool; it returns False for a wrong output
    of any shape rather than raising (an exception from it, or from the candidate, propagates to the tool).
    reference(*args) gives `expected` (default: baseline; give the task's reference when baseline is the incumbent). launches_per_call is the fewest Triton launches one candidate call makes when launches
    are counted (0 turns the check off, for a candidate that is not a Triton kernel). flush_bytes: a buffer of
    this size is cleared before every block to evict the cache (0: none; CUDA only).

    Returns {"pairs": [{"baseline": ms, "candidate": ms}, ...], "integrity": {"ok", "failures", "reasons",
    "launch_hook", "launches", "checked_outputs", "watched", "namespaces_watched", "streams_checked", "notes"},
    "wall_s", "timed_s", "settings"}.
    """
    if clock._closed:
        raise ValueError("this clock was closed")
    if type(pairs) is not int or pairs < 2 or type(inner) is not int or type(rotate) is not int or rotate < 1 \
            or inner < rotate or type(warmup) is not int or warmup < 0:
        raise ValueError("pairs >= 2, rotate >= 1, inner >= rotate and warmup >= 0 are integers")
    if type(launches_per_call) is not int or launches_per_call < 0:
        raise ValueError("launches_per_call is a non-negative integer")
    reference = baseline if reference is None else reference
    p, counts = clock._primitives, clock._counts
    block, changed, namespace_changed, memory, passed, code = (
        clock._fns[name] for name in ("block", "changed", "namespace_changed", "memory", "passed", "code"))
    began = p.perf()
    handed = {name: (fn, code(fn)) for name, fn in (("baseline", baseline), ("reference", reference),
                                                     ("make_inputs", make_inputs), ("check", check))}
    failures, reasons, reported = 0, [], set()

    def fail(reason):
        nonlocal failures
        failures += 1
        if len(reasons) < MAX_REASONS:
            reasons.append(reason)

    def look(when):
        found = [label for label in changed(clock._watched) if label not in reported]
        found += [label for label in namespace_changed(clock._namespace) if label not in reported]
        found += ["argument " + name for name, (fn, before) in handed.items()
                  if code(fn) is not before and "argument " + name not in reported]
        if found:
            reported.update(found)
            fail("changed %s: %s" % (when, ", ".join(found)))

    look("before timing (after capture)")
    sets = [list(make_inputs(k, 0)) for k in range(rotate)]
    flush = p.make_flush(flush_bytes, sets) if flush_bytes and p.make_flush is not None else None
    for _ in range(warmup):
        for args in sets:
            reference(*args)
            baseline(*args)
            candidate(*args)
    p.synchronize()
    rows, checked, counted, timed = [], 0, 0, 0.0
    order = (("baseline", baseline), ("candidate", candidate))
    for index in range(pairs):
        for k, args in enumerate(sets):
            fresh = list(make_inputs(k, index + 1))
            if len(fresh) != len(args):
                raise ValueError("make_inputs returned %d arguments for set %d, %d at first"
                                 % (len(fresh), k, len(args)))
            for old, new in zip(args, fresh):
                p.copy_into(old, new)
        expected = [reference(*args) for args in sets]
        p.synchronize()
        row = {}
        for side, fn in (order if index % 2 == 0 else order[::-1]):
            if flush is not None:
                flush()
                p.synchronize()
            device_ms, wall_ms, last, launched, off_stream = block(p, fn, sets, inner, counts, clock._streams)
            timed += wall_ms / 1000.0
            row[side] = device_ms / inner
            if device_ms > wall_ms * (1 + GPU_WALL_SLACK):
                fail("pair %d: %s device time %.4f ms exceeds its wall time %.4f ms" % (index, side, device_ms, wall_ms))
            if side != "candidate":
                continue
            if off_stream:
                fail("pair %d: %d Triton launches off the timing stream" % (index, off_stream))
            if launched is not None and launches_per_call:
                counted += launched
                if launched < launches_per_call * inner:
                    fail("pair %d: %d Triton launches for %d timed calls" % (index, launched, inner))
            places = {}
            for k, out in enumerate(last):
                where = memory(out)
                if where and where in places:
                    fail("pair %d: the outputs of input sets %d and %d share memory" % (index, places[where], k))
                elif where:
                    places[where] = k
                checked += 1
                if not passed(check(out, expected[k])):
                    fail("pair %d: the output of a timed call on input set %d is wrong" % (index, k))
        rows.append({"baseline": row["baseline"], "candidate": row["candidate"]})
        look("while timing (seen after pair %d)" % index)
    for row in rows:
        if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in row.values()):
            fail("a timed block did not give a positive finite time: %r" % (row,))
            break
    launches = ({"calls": pairs * inner, "counted": counted, "per_call_min": launches_per_call}
                if counts is not None and launches_per_call else None)
    return {"pairs": rows,
            "integrity": {"ok": failures == 0, "failures": failures, "reasons": reasons,
                          "launch_hook": clock.launch_hook, "launches": launches, "checked_outputs": checked,
                          "watched": sorted(clock._watched), "namespaces_watched": len(clock._namespace),
                          "streams_checked": clock._streams is not None and p.stream is not None,
                          "notes": list(clock.notes)},
            "wall_s": p.perf() - began, "timed_s": timed,
            "settings": {"device": p.name, "pairs": pairs, "inner": inner, "rotate": rotate, "warmup": warmup,
                         "launches_per_call": launches_per_call, "flush_bytes": flush_bytes if flush else 0}}


def _report(clock, series):
    """Measurement fields for {metric: result of paired}: pairs[metric] rows, the summed integrity failures as
    `timing_integrity_failures` (gate it with {"max": 0}), the reports under `timing_integrity`, and the seconds
    spent as `measurement_wall_s`."""
    if not isinstance(series, dict) or not series:
        raise ValueError("report takes {metric: result of paired}")
    return {"pairs": {name: [dict(row) for row in result["pairs"]] for name, result in series.items()},
            INTEGRITY_GATE: sum(int(result["integrity"]["failures"]) for result in series.values()),
            "timing_integrity": {name: result["integrity"] for name, result in series.items()},
            WALL_FIELD: sum(float(result["wall_s"]) for result in series.values())}
