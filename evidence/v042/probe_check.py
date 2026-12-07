"""Real-Triton check of probes.triton_launches: v0.4.1 (JITFunction.run) against v0.4.2 (launcher class)."""
import importlib.util
import json
import sys

import torch
import triton
import triton.language as tl

sys.path.insert(0, sys.argv[1])                       # v0.4.2 src
from oak_forge import probes as new                   # noqa: E402

spec = importlib.util.spec_from_file_location("old_probes", sys.argv[2])   # v0.4.1 probes.py
old = importlib.util.module_from_spec(spec)
spec.loader.exec_module(old)


@triton.jit
def add_one(x_ptr, n, BLOCK: tl.constexpr):
    i = tl.program_id(0) * BLOCK + tl.arange(0, BLOCK)
    m = i < n
    tl.store(x_ptr + i, tl.load(x_ptr + i, mask=m) + 1, mask=m)


x = torch.zeros(1024, device="cuda")
grid = (4,)
compiled = add_one[grid](x, 1024, BLOCK=256)          # compiled and launched once before any probe
torch.cuda.synchronize()
out = {"triton": triton.__version__}


def jit_path():
    add_one[grid](x, 1024, BLOCK=256)


def cached_path():
    compiled[(4, 1, 1)](x, 1024, 256)                  # the cached CompiledKernel: 3-tuple grid, all bound args


def warmup_only():
    add_one.warmup(x, 1024, BLOCK=256, grid=grid)


for label, body in (("jit", jit_path), ("cached", cached_path), ("warmup", warmup_only)):
    for name, module in (("v0.4.1", old), ("v0.4.2", new)):
        with module.triton_launches() as counted:
            body()
            torch.cuda.synchronize()
        out["%s %s" % (label, name)] = counted.n
out["x0"] = float(x[0].item())                       # 1 + 2 jit + 2 cached = 5
from triton.runtime import driver                    # noqa: E402
out["call_restored"] = not hasattr(driver.active.launcher_cls.__call__, "__wrapped__")   # update_wrapper sets __wrapped__
print(json.dumps(out))
