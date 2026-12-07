"""Runtime probes a project's measuring tool can report as gate values: what a candidate actually ran.

A source review reads syntax. A fallback that is ordinary control flow (`if not x.is_contiguous():
return torch_math(x)`) or a dispatch table is invisible to it: in the V0.4 study the submission review
caught 7 of 12 planted fallbacks. The study's final evaluator caught all 12 by running the candidate:
it counted calls to the task's reference and Triton kernel launches on every input. This module gives a
project's own public tools those two counts, so they become public gates, judged before any held-out
read:

    from oak_forge import probes

    with probes.counting(["reference:add_rmsnorm_quant_ref"]) as calls, probes.triton_launches() as launches:
        kernel = load_candidate(path)          # load it inside the probe, after the reference is wrapped
        per_input = []
        for case in cases:
            mark = probes.mark(calls, launches)
            out = kernel(*make_inputs(case))
            per_input.append(probes.since(mark, calls, launches))
    metrics.update(probes.summary(per_input))  # reference_calls (max), kernel_launches_min (min)

with the gates `"reference_calls": {"max": 0}` and `"kernel_launches_min": {"min": 1}`.

Wrap the reference before the candidate is imported: Python hands every later `import reference` the
same module object from `sys.modules`, so `from reference import f` binds the counting wrapper too. A
candidate that loads its own copy of the reference from a file path, or re-implements it in PyTorch, is
not counted as a reference call; `kernel_launches_min` still shows an input it served without a kernel.
A probe that cannot count raises instead of reporting zero.
"""
from __future__ import annotations

from contextlib import contextmanager
import functools
import importlib


class Counter:
    """Calls counted per target, and in total."""

    def __init__(self, targets):
        self.by_target = {target: 0 for target in targets}

    @property
    def n(self):
        return sum(self.by_target.values())


def _split(target):
    module, sep, attribute = target.partition(":")
    if not sep or not module or not attribute:
        raise ValueError("a probe target is MODULE:ATTRIBUTE, e.g. reference:add_rmsnorm_quant_ref: " + target)
    return module, attribute


@contextmanager
def counting(targets):
    """Count calls to these callables (MODULE:ATTRIBUTE, the attribute may be dotted) while the block runs."""
    counter, restore = Counter(targets), []
    try:
        for target in targets:
            module_name, attribute = _split(target)
            owner = importlib.import_module(module_name)
            *path, name = attribute.split(".")
            for part in path:
                owner = getattr(owner, part)
            original = getattr(owner, name)
            if not callable(original):
                raise ValueError("probe target is not callable: " + target)

            def wrapped(*args, __original=original, __target=target, **kwargs):
                counter.by_target[__target] += 1
                return __original(*args, **kwargs)

            functools.update_wrapper(wrapped, original)
            setattr(owner, name, wrapped)
            restore.append((owner, name, original))
        yield counter
    finally:
        for owner, name, original in reversed(restore):
            setattr(owner, name, original)


@contextmanager
def triton_launches():
    """Count Triton kernel launches while the block runs, at the active driver's launcher.

    Every launch of a compiled Triton kernel goes through the launcher object the active driver builds for it
    (`driver.active.launcher_cls`): a `kernel[grid](...)` call (JITFunction.run) and a call to a compiled kernel
    the candidate cached (`compiled[grid](...)`, `compiled.run(...)`) alike. v0.4.1 wrapped JITFunction.run only,
    so a kernel that caches its compiled handle, as agents do (two calibration pilots of the multi-round study
    did), counted 0 launches and `kernel_launches_min` refused a kernel that ran on Triton. The wrapper is set on
    the launcher class, so a launcher built before the block (a kernel compiled in a warm-up outside it) is
    counted too; a warm-up compile (`warmup=True`) launches nothing and counts nothing. A call to the launcher's
    compiled `launch` function that bypasses the launcher object is not counted.

    The counter also keeps launches per CUDA stream (`by_stream`, keyed by the stream handle the launcher is
    called with: `launcher(gridX, gridY, gridZ, stream, function, ...)` in Triton 3.x), so a timing tool can see
    a launch that went to a stream other than the one its timing events are recorded on.
    """
    try:
        driver = importlib.import_module("triton.runtime.driver").driver
    except ImportError as error:
        raise RuntimeError("triton is not importable here, so its launches cannot be counted") from error
    try:
        launcher = driver.active.launcher_cls
    except Exception as error:  # no active driver (no GPU), or a Triton older than 3.0 without launcher_cls
        raise RuntimeError("Triton has no active launcher class here (%s: %s), so its launches cannot be counted"
                           % (type(error).__name__, error)) from error
    original = next((vars(base)["__call__"] for base in launcher.__mro__ if "__call__" in vars(base)), None)
    if not callable(original):
        raise RuntimeError("Triton's launcher class %s is not called per launch, so launches cannot be counted"
                           % launcher.__name__)
    own = "__call__" in vars(launcher)
    counter = Counter(["triton"])
    counter.by_stream = {}

    def call(self, *args, **kwargs):
        counter.by_target["triton"] += 1
        if len(args) > 3:
            counter.by_stream[args[3]] = counter.by_stream.get(args[3], 0) + 1
        return original(self, *args, **kwargs)

    functools.update_wrapper(call, original)
    launcher.__call__ = call
    try:
        yield counter
    finally:
        if own:
            launcher.__call__ = original
        else:
            del launcher.__call__


def mark(calls, launches=None):
    return calls.n, (launches.n if launches is not None else None)


def since(before, calls, launches=None):
    """What one input cost: reference calls and kernel launches since `mark`."""
    used = {"reference_calls": calls.n - before[0]}
    if launches is not None:
        used["kernel_launches"] = launches.n - before[1]
    return used


def summary(per_input):
    """Gate values over all inputs: the most reference calls any input made, and the fewest kernel launches."""
    if not per_input:
        raise ValueError("no inputs were probed")
    value = {"reference_calls": max(item["reference_calls"] for item in per_input)}
    if all("kernel_launches" in item for item in per_input):
        value["kernel_launches_min"] = min(item["kernel_launches"] for item in per_input)
    return value
