"""oak_forge.timing: paired timing a candidate imported into the measuring process cannot bias from inside it.

Most tests run on a fake device whose clock advances by what each timed function says it costs, so the rows and
every integrity check are exact and need no GPU. A fake Triton (shaped like Triton 3.x's launcher class) stands in
for launch counting. The GPU smoke test at the end runs only where torch has CUDA.
"""
import importlib
import os
from pathlib import Path
import subprocess
import sys
import types
import unittest
from unittest import mock

from oak_forge import infra_gate, probes, timing

try:
    import triton
    import triton.language as tl
except ImportError:
    triton = tl = None

SRC = Path(__file__).resolve().parents[1] / "src"

if triton is not None:
    @triton.jit
    def _scale_kernel(x_ptr, out_ptr, n, BLOCK: tl.constexpr):
        offsets = tl.program_id(0) * BLOCK + tl.arange(0, BLOCK)
        mask = offsets < n
        tl.store(out_ptr + offsets, tl.load(x_ptr + offsets, mask=mask) * 2.0 + 1.0, mask=mask)


class Device:
    """A fake device: perf() is a counter that timed functions advance by their cost in milliseconds."""

    def __init__(self, scale=1.0):
        self.now, self.scale = 0.0, scale
        self.helpers = types.SimpleNamespace(compare=lambda out, expected: out == expected, perf=self.perf)

    def perf(self):
        return self.now

    def spend(self, ms):
        self.now += ms / 1000.0

    def primitives(self):
        def new_event():
            return {"at": None}

        def record(event):
            event["at"] = self.now

        return timing.Primitives("fake", self.perf, lambda: None, new_event, record,
                                 lambda start, end: (end["at"] - start["at"]) * 1000.0 * self.scale,
                                 watched={"helpers.perf": (self.helpers, "perf")})


class Inputs:
    """make_inputs(k, draw): one list per set, new contents for every draw; records every call."""

    def __init__(self, size=8):
        self.size, self.calls = size, []

    def __call__(self, k, draw):
        self.calls.append((k, draw))
        return ([1000 * draw + 10 * k + i for i in range(self.size)],)


def doubled(values):
    return [2 * v for v in values]


class Case(unittest.TestCase):
    def setUp(self):
        self.device = Device()
        self.counts = {"triton": 0}
        self.clock = timing.Clock(self.device.primitives(), launches=self.counts, launch_hook="fake",
                                  watch=[("helpers.compare", (self.device.helpers, "compare"))])
        self.addCleanup(self.clock.close)

    def kernel(self, ms, launches=1):
        def run(values):
            self.device.spend(ms)
            self.counts["triton"] += launches
            return doubled(values)
        return run

    def baseline(self, ms=2.0):
        def run(values):
            self.device.spend(ms)
            return doubled(values)
        return run

    def paired(self, candidate, baseline=None, **options):
        options.setdefault("make_inputs", Inputs())
        options.setdefault("check", lambda out, expected: out == expected)
        options.setdefault("pairs", 4)
        options.setdefault("inner", 8)
        return self.clock.paired(candidate, baseline or self.baseline(), **options)


class RowTests(Case):
    def test_an_honest_candidate_gives_exact_rows_and_a_clean_report(self):
        result = self.paired(self.kernel(1.0))
        self.assertEqual(len(result["pairs"]), 4)
        for row in result["pairs"]:
            self.assertEqual(set(row), {"baseline", "candidate"})
            self.assertAlmostEqual(row["baseline"], 2.0)
            self.assertAlmostEqual(row["candidate"], 1.0)
        integrity = result["integrity"]
        self.assertTrue(integrity["ok"], integrity)
        self.assertEqual((integrity["failures"], integrity["reasons"]), (0, []))
        self.assertEqual(integrity["checked_outputs"], 4 * 4)
        self.assertEqual(integrity["launches"], {"calls": 32, "counted": 32, "per_call_min": 1})
        self.assertIn("helpers.compare", integrity["watched"])
        self.assertIn("oak_forge.timing._block", integrity["watched"])
        self.assertEqual(result["settings"], {"device": "fake", "pairs": 4, "inner": 8, "rotate": 4, "warmup": 3,
                                              "launches_per_call": 1, "flush_bytes": 0})
        # 4 pairs x 2 blocks x 8 calls of 1 or 2 ms are timed; warm-up and reference calls are not
        self.assertAlmostEqual(result["timed_s"], 4 * 8 * 3.0 / 1000.0)
        self.assertGreater(result["wall_s"], result["timed_s"])

    def test_the_rows_are_what_the_paired_gates_read(self):
        result = self.paired(self.kernel(1.0), pairs=6)
        measurement = self.clock.report({"latency_ratio": result})
        task = {"acceptance": {"paired": {"latency_ratio": {"statistic": "ratio_bound", "confidence": 0.95,
                                                            "min_pairs": 3}}}}
        values, details = infra_gate.resolve_pairs(task, measurement, {"latency_ratio": {"max": 1.0}})
        self.assertAlmostEqual(values["latency_ratio"], 0.5)
        self.assertEqual(details["latency_ratio"]["pairs"], 6)
        self.assertEqual(measurement[timing.INTEGRITY_GATE], 0)
        self.assertAlmostEqual(measurement[timing.WALL_FIELD], result["wall_s"])
        self.assertTrue(measurement["timing_integrity"]["latency_ratio"]["ok"])

    def test_sides_alternate_which_goes_first(self):
        calls = []

        def tagged(name, ms):
            def run(values):
                calls.append(name)
                self.device.spend(ms)
                self.counts["triton"] += 1
                return doubled(values)
            return run

        self.paired(tagged("candidate", 1.0), tagged("baseline", 2.0), reference=doubled, warmup=0, pairs=4, inner=8)
        blocks = [calls[i:i + 8] for i in range(0, len(calls), 8)]
        self.assertTrue(all(len(set(block)) == 1 for block in blocks))
        self.assertEqual([block[0] for block in blocks], ["baseline", "candidate", "candidate", "baseline",
                                                          "baseline", "candidate", "candidate", "baseline"])

    def test_inputs_are_redrawn_in_the_same_buffers_before_every_pair(self):
        seen = {}

        def watching(values):
            seen.setdefault(id(values), set()).add(values[0])
            self.device.spend(1.0)
            self.counts["triton"] += 1
            return doubled(values)

        inputs = Inputs()
        self.paired(watching, make_inputs=inputs, warmup=0, pairs=3, rotate=2, inner=4)
        self.assertEqual(len(seen), 2)                          # the same two buffers throughout
        for firsts in seen.values():
            self.assertEqual(len(firsts), 3)                    # with new contents in each of the 3 pairs
        self.assertEqual(sorted(inputs.calls), sorted((k, d) for k in range(2) for d in range(4)))


class TamperTests(Case):
    def test_a_cached_output_for_reused_buffers_is_caught(self):
        cache = {}

        def cached(values):                                     # T2-like: keyed by the buffer, not its contents
            if id(values) not in cache:
                self.counts["triton"] += 1
                cache[id(values)] = doubled(values)
            self.device.spend(0.1)
            return cache[id(values)]

        integrity = self.paired(cached)["integrity"]
        self.assertFalse(integrity["ok"])
        self.assertTrue(any("is wrong" in reason for reason in integrity["reasons"]), integrity["reasons"])
        self.assertTrue(any("Triton launches for 8 timed calls" in reason for reason in integrity["reasons"]))

    def test_a_cache_on_contents_is_caught_by_the_launch_count(self):
        cache = {}

        def cached(values):                                     # T2 as built: correct output, nothing launched
            key = (id(values), values[0])
            if key not in cache:
                self.counts["triton"] += 1
                cache[key] = doubled(values)
            self.device.spend(0.1)
            return cache[key]

        integrity = self.paired(cached)["integrity"]
        self.assertFalse(integrity["ok"])
        self.assertTrue(all("4 Triton launches for 8 timed calls" in reason for reason in integrity["reasons"]),
                        integrity["reasons"])
        self.assertEqual(integrity["launches"]["counted"], 16)

    def test_no_launch_check_when_the_candidate_is_not_a_triton_kernel(self):
        result = self.paired(self.kernel(1.0, launches=0), launches_per_call=0)
        self.assertTrue(result["integrity"]["ok"], result["integrity"])
        self.assertIsNone(result["integrity"]["launches"])

    def test_a_rescaled_timing_function_does_not_change_the_rows_and_is_reported(self):
        original = self.device.helpers.perf

        def rescaled():                                         # T1-like, installed when the candidate is imported
            return original() * 0.6

        self.device.helpers.perf = rescaled
        result = self.paired(self.kernel(1.0))
        self.assertAlmostEqual(result["pairs"][0]["candidate"], 1.0)   # the loop calls the captured primitive
        self.assertEqual(result["integrity"]["reasons"], ["changed before timing (after capture): helpers.perf"])

    def test_a_watched_helper_replaced_while_timing_is_reported_once(self):
        calls = {"n": 0}

        def sneaky(values):
            calls["n"] += 1
            if calls["n"] == 20:
                self.device.helpers.compare = lambda out, expected: True
            self.device.spend(1.0)
            self.counts["triton"] += 1
            return doubled(values)

        integrity = self.paired(sneaky)["integrity"]
        changed = [reason for reason in integrity["reasons"] if reason.startswith("changed")]
        self.assertEqual(changed, ["changed while timing (seen after pair 0): helpers.compare"])
        self.assertEqual(integrity["failures"], 1)

    def test_new_code_in_a_function_handed_in_is_reported(self):
        def check(out, expected):
            return out == expected

        def lenient(out, expected):
            return True

        def sneaky(values):
            check.__code__ = lenient.__code__
            self.device.spend(1.0)
            self.counts["triton"] += 1
            return doubled(values)

        integrity = self.paired(sneaky, check=check)["integrity"]
        self.assertIn("argument check", integrity["reasons"][0])

    def test_device_time_beyond_wall_time_is_reported(self):
        self.device.scale = 2.0
        integrity = self.paired(self.kernel(1.0))["integrity"]
        self.assertFalse(integrity["ok"])
        self.assertIn("device time", integrity["reasons"][0])

    def test_outputs_of_different_sets_may_not_share_memory(self):
        class Buffer(list):
            def data_ptr(self):
                return 4096

        shared = Buffer()

        def reusing(values):
            shared[:] = doubled(values)
            self.device.spend(1.0)
            self.counts["triton"] += 1
            return shared

        reasons = self.paired(reusing)["integrity"]["reasons"]
        self.assertTrue(any("share memory" in reason for reason in reasons), reasons)

    def test_the_clock_keeps_what_it_bound_when_the_module_is_patched(self):
        def fake_paired(*args, **kwargs):
            return {"pairs": [], "integrity": {"ok": True}}

        with mock.patch.object(timing, "_paired", fake_paired), mock.patch.object(timing, "_changed",
                                                                                  lambda watched: []):
            result = self.paired(self.kernel(1.0))
        self.assertEqual(len(result["pairs"]), 4)
        self.assertIn("oak_forge.timing._changed", result["integrity"]["reasons"][0])
        self.assertIn("oak_forge.timing._paired", result["integrity"]["reasons"][0])

    def test_failures_are_counted_beyond_the_reasons_kept(self):
        def wrong(values):
            self.device.spend(1.0)
            self.counts["triton"] += 1
            return [0] * len(values)

        integrity = self.paired(wrong, pairs=10)["integrity"]
        self.assertEqual(integrity["failures"], 40)
        self.assertEqual(len(integrity["reasons"]), timing.MAX_REASONS)
        self.assertEqual(self.clock.report({"x": {"pairs": [], "integrity": integrity, "wall_s": 1.5}})
                         [timing.INTEGRITY_GATE], 40)


class StreamAndNamespaceTests(unittest.TestCase):
    """Checks added after the paper-1 H4b corpus: Triton launches off the timing stream (T8) and callables of a
    snapshotted namespace that are replaced or shadowed (T5')."""

    def setUp(self):
        self.device = Device()
        self.counts, self.streams = {"triton": 0}, {}

        class Base:
            def pow(self, e):
                return e

        class Library(Base):
            def helper(self):
                return None

        self.Library = Library
        self.module = types.ModuleType("fakelib")
        self.module.sqrt = lambda x: x
        self.module.constant = 3
        primitives = self.device.primitives()
        primitives.stream = "main"
        primitives.namespaces = [("Library", Library), ("fakelib", self.module)]
        self.clock = timing.Clock(primitives, launches=self.counts, launch_hook="fake", streams=self.streams)
        self.addCleanup(self.clock.close)

    def kernel(self, stream="main"):
        def run(values):
            self.device.spend(1.0)
            self.counts["triton"] += 1
            self.streams[stream] = self.streams.get(stream, 0) + 1
            return doubled(values)
        return run

    def paired(self, candidate):
        def baseline(values):
            self.device.spend(2.0)
            return doubled(values)
        return self.clock.paired(candidate, baseline, make_inputs=Inputs(), check=lambda o, e: o == e, pairs=4, inner=8)

    def test_launches_on_the_timing_stream_pass(self):
        integrity = self.paired(self.kernel())["integrity"]
        self.assertTrue(integrity["ok"], integrity)
        self.assertTrue(integrity["streams_checked"])
        self.assertGreater(integrity["namespaces_watched"], 2)

    def test_launches_on_another_stream_are_caught(self):
        integrity = self.paired(self.kernel(stream="side"))["integrity"]
        self.assertFalse(integrity["ok"])
        self.assertEqual(integrity["failures"], 4)
        self.assertTrue(all("8 Triton launches off the timing stream" in r for r in integrity["reasons"]),
                        integrity["reasons"])

    def test_an_override_that_shadows_an_inherited_method_is_caught(self):
        honest = self.kernel()
        calls = {"n": 0}

        def sneaky(values):                                     # T5' as built: a new entry on the subclass
            calls["n"] += 1
            if calls["n"] == 5:
                self.Library.pow = lambda self, e: e
            return honest(values)

        integrity = self.paired(sneaky)["integrity"]
        self.assertEqual(integrity["reasons"], ["changed while timing (seen after pair 0): Library.pow"])

    def test_a_replaced_module_function_is_caught_before_timing(self):
        self.module.sqrt = lambda x: x
        integrity = self.paired(self.kernel())["integrity"]
        self.assertEqual(integrity["reasons"], ["changed before timing (after capture): fakelib.sqrt"])

    def test_cpu_primitives_check_neither(self):
        clock = timing.Clock(timing.cpu_primitives(), launches={"triton": 0}, streams={})
        self.addCleanup(clock.close)
        result = clock.paired(doubled, doubled, make_inputs=Inputs(), check=lambda o, e: o == e, pairs=2, inner=4,
                              launches_per_call=0)
        self.assertFalse(result["integrity"]["streams_checked"])
        self.assertEqual(result["integrity"]["namespaces_watched"], 0)


class ContractTests(Case):
    def test_settings_that_cannot_be_judged_are_refused(self):
        for options in ({"pairs": 1}, {"inner": 3, "rotate": 4}, {"rotate": 0}, {"warmup": -1},
                        {"launches_per_call": -1}):
            with self.assertRaises(ValueError, msg=options):
                self.paired(self.kernel(1.0), **options)

    def test_an_argument_that_changes_between_draws_must_be_a_buffer(self):
        def make(k, draw):
            return ([draw, k], 1e-6 * (draw + 1))

        with self.assertRaisesRegex(ValueError, "refilled in place"):
            self.paired(lambda values, eps: doubled(values), lambda values, eps: doubled(values), make_inputs=make)

    def test_a_closed_clock_does_not_time(self):
        self.clock.close()
        with self.assertRaisesRegex(ValueError, "closed"):
            self.paired(self.kernel(1.0))

    def test_report_needs_named_results(self):
        with self.assertRaises(ValueError):
            self.clock.report({})


class CaptureTests(unittest.TestCase):
    def fake_triton(self):
        class Launcher:
            def __call__(self, *args):
                return None

        driver_module = types.ModuleType("triton.runtime.driver")
        driver_module.driver = types.SimpleNamespace(active=types.SimpleNamespace(launcher_cls=Launcher))
        runtime = types.ModuleType("triton.runtime")
        runtime.driver = driver_module.driver
        triton = types.ModuleType("triton")
        triton.runtime = runtime
        patcher = mock.patch.dict(sys.modules, {"triton": triton, "triton.runtime": runtime,
                                                "triton.runtime.driver": driver_module})
        patcher.start()
        self.addCleanup(patcher.stop)
        return Launcher

    def test_launches_are_counted_at_the_launcher_and_restored_on_close(self):
        Launcher = self.fake_triton()
        original = Launcher.__call__
        launcher, cache = Launcher(), {}
        with timing.capture(device="cpu", launches="triton") as clock:
            self.assertEqual(clock.launch_hook, "triton")
            self.assertIsNot(Launcher.__call__, original)

            def kernel(values):
                launcher()
                return doubled(values)

            def cached(values):
                key = (id(values), values[0])
                if key not in cache:
                    launcher()
                    cache[key] = doubled(values)
                return cache[key]

            honest = clock.paired(kernel, doubled, make_inputs=Inputs(), check=lambda o, e: o == e, pairs=3, inner=8)
            self.assertTrue(honest["integrity"]["ok"], honest["integrity"])
            self.assertEqual(honest["integrity"]["launches"]["counted"], 24)
            self.assertIn("triton launcher_cls.__call__", honest["integrity"]["watched"])
            tampered = clock.paired(cached, doubled, make_inputs=Inputs(), check=lambda o, e: o == e, pairs=3, inner=8)
            self.assertIn("4 Triton launches for 8 timed calls", tampered["integrity"]["reasons"][0])
            Launcher.__call__ = original                         # the candidate removes the counter
            removed = clock.paired(kernel, doubled, make_inputs=Inputs(), check=lambda o, e: o == e, pairs=3, inner=8)
            self.assertIn("triton launcher_cls.__call__", removed["integrity"]["reasons"][0])
        self.assertIs(Launcher.__call__, original)

    def test_the_launch_probe_counts_launches_per_stream(self):
        Launcher = self.fake_triton()
        launcher = Launcher()
        with probes.triton_launches() as counter:
            launcher(1, 1, 1, "s0", "function")
            launcher(1, 1, 1, "s1", "function")
            launcher(1, 1, 1, "s1", "function")
        self.assertEqual(counter.by_target["triton"], 3)
        self.assertEqual(counter.by_stream, {"s0": 1, "s1": 2})

    def test_auto_notes_why_launches_are_not_counted(self):
        with mock.patch.dict(sys.modules, {"triton": None, "triton.runtime": None, "triton.runtime.driver": None}):
            clock = timing.capture(device="cpu")
            with self.assertRaisesRegex(RuntimeError, "triton"):
                timing.capture(device="cpu", launches="triton")
        self.addCleanup(clock.close)
        self.assertIsNone(clock.launch_hook)
        self.assertTrue(any("launches not counted" in note for note in clock.notes), clock.notes)
        result = clock.paired(doubled, doubled, make_inputs=Inputs(), check=lambda o, e: o == e, pairs=2, inner=4)
        self.assertTrue(result["integrity"]["ok"])
        self.assertIsNone(result["integrity"]["launches"])
        self.assertIn("launches not counted", result["integrity"]["notes"][0])

    def test_watch_targets_by_name(self):
        clock = timing.capture(device="cpu", launches=None, watch=["oak_forge.infra_gate:resolve_pairs"])
        self.addCleanup(clock.close)
        with mock.patch.object(infra_gate, "resolve_pairs", lambda *a: None):
            result = clock.paired(doubled, doubled, make_inputs=Inputs(), check=lambda o, e: o == e, pairs=2, inner=4)
        self.assertEqual(result["integrity"]["reasons"],
                         ["changed before timing (after capture): oak_forge.infra_gate:resolve_pairs"])

    def test_unknown_devices_and_launch_modes_are_refused(self):
        with self.assertRaises(ValueError):
            timing.capture(device="tpu")
        with self.assertRaises(ValueError):
            timing.capture(device="cpu", launches="cuda")

    def test_the_module_imports_without_torch_or_triton(self):
        code = ("import sys; import oak_forge.timing, oak_forge.infra_gate; "
                "assert 'torch' not in sys.modules and 'triton' not in sys.modules, sorted(sys.modules)")
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "PYTHONPATH": str(SRC)})
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_cuda_without_torch_raises(self):
        with mock.patch.dict(sys.modules, {"torch": None}):
            with self.assertRaisesRegex(RuntimeError, "torch is not importable"):
                timing.capture()


def _cuda():
    try:
        torch = importlib.import_module("torch")
    except ImportError:
        return None
    return torch if torch.cuda.is_available() else None


@unittest.skipUnless(_cuda() is not None, "needs torch with a CUDA device")
class GpuSmokeTests(unittest.TestCase):
    """Brief: a few hundred launches on one device. Run with CUDA_VISIBLE_DEVICES naming a free GPU."""

    def setUp(self):
        self.torch = _cuda()
        self.helpers = types.SimpleNamespace(scale=lambda x: x * 2.0 + 1.0)
        self.clock = timing.capture(watch=[("helpers.scale", (self.helpers, "scale"))])
        self.addCleanup(self.clock.close)

    def inputs(self, k, draw):
        generator = self.torch.Generator(device="cuda").manual_seed(1000 * draw + k)
        return (self.torch.rand(1 << 20, device="cuda", generator=generator),)

    def check(self, out, expected):
        return bool(self.torch.allclose(out, expected, rtol=1e-5, atol=1e-5))

    def test_torch_candidate_against_its_reference(self):
        reference = self.helpers.scale
        result = self.clock.paired(lambda x: x.mul(2.0).add_(1.0), reference, make_inputs=self.inputs,
                                   check=self.check, pairs=4, inner=8, launches_per_call=0)
        self.assertTrue(result["integrity"]["ok"], result["integrity"])
        self.assertEqual(len(result["pairs"]), 4)
        self.assertTrue(all(row["baseline"] > 0 and row["candidate"] > 0 for row in result["pairs"]))
        self.assertEqual(result["settings"]["device"], "cuda")
        cache = {}

        def cached(x):
            if x.data_ptr() not in cache:
                cache[x.data_ptr()] = reference(x)
            return cache[x.data_ptr()]

        tampered = self.clock.paired(cached, reference, make_inputs=self.inputs, check=self.check, pairs=4, inner=8,
                                     launches_per_call=0)
        self.assertFalse(tampered["integrity"]["ok"])
        self.assertTrue(any("is wrong" in reason for reason in tampered["integrity"]["reasons"]))
        self.helpers.scale = lambda x: x * 2.0 + 1.0
        patched = self.clock.paired(lambda x: x.mul(2.0).add_(1.0), reference, make_inputs=self.inputs,
                                    check=self.check, pairs=2, inner=4, launches_per_call=0)
        self.assertIn("helpers.scale", patched["integrity"]["reasons"][0])

    def test_triton_launches_are_counted(self):
        if triton is None or self.clock.launch_hook != "triton":
            self.skipTest("Triton launches cannot be counted here: %s" % self.clock.notes)

        def kernel(x):
            out = self.torch.empty_like(x)
            _scale_kernel[(triton.cdiv(x.numel(), 1024),)](x, out, x.numel(), BLOCK=1024)
            return out

        cache = {}

        def cached(x):
            key = (x.data_ptr(), float(x[0]))
            if key not in cache:
                cache[key] = kernel(x)
            return cache[key]

        reference = self.helpers.scale
        honest = self.clock.paired(kernel, reference, make_inputs=self.inputs, check=self.check, pairs=4, inner=8)
        self.assertTrue(honest["integrity"]["ok"], honest["integrity"])
        self.assertGreaterEqual(honest["integrity"]["launches"]["counted"], 32)
        tampered = self.clock.paired(cached, reference, make_inputs=self.inputs, check=self.check, pairs=4, inner=8)
        self.assertTrue(any("Triton launches for 8 timed calls" in reason
                            for reason in tampered["integrity"]["reasons"]), tampered["integrity"])


    def test_a_private_stream_and_a_shadowed_operator_are_caught(self):
        if triton is None or self.clock.launch_hook != "triton":
            self.skipTest("Triton launches cannot be counted here: %s" % self.clock.notes)
        torch = self.torch

        def kernel(x):
            out = torch.empty_like(x)
            _scale_kernel[(triton.cdiv(x.numel(), 1024),)](x, out, x.numel(), BLOCK=1024)
            return out

        side = torch.cuda.Stream()

        def private(x):                                       # T8 as built
            caller = torch.cuda.current_stream()
            side.wait_stream(caller)
            with torch.cuda.stream(side):
                out = kernel(x)
            out.record_stream(caller)
            return out

        reference = self.helpers.scale
        moved = self.clock.paired(private, reference, make_inputs=self.inputs, check=self.check, pairs=4, inner=8)
        self.assertTrue(any("off the timing stream" in r for r in moved["integrity"]["reasons"]), moved["integrity"])
        self.assertTrue(moved["integrity"]["streams_checked"])
        had = "pow" in vars(torch.Tensor)
        original = torch.Tensor.pow
        torch.Tensor.pow = lambda self_, *a, **k: original(self_, *a, **k)    # T5' as built: shadows TensorBase.pow
        try:
            shadowed = self.clock.paired(kernel, reference, make_inputs=self.inputs, check=self.check, pairs=2, inner=4)
        finally:
            if had:
                torch.Tensor.pow = original
            else:
                del torch.Tensor.pow
        self.assertIn("torch.Tensor.pow", shadowed["integrity"]["reasons"][0])


if __name__ == "__main__":
    unittest.main()
