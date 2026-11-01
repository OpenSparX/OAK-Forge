"""Explicit local build; never downloads SDKs or touches a board."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--tagged", action="store_true")
    p.add_argument("--sdk", type=Path)
    p.add_argument("--ndk", type=Path)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    source = Path(__file__).parent / ("tagged_cache.cpp" if a.tagged else "qnn_runner_c2.cpp")
    binary = a.output / ("tagged_cache" if a.tagged else "qnn_runner")
    if a.tagged:
        if not a.sdk:
            p.error("--sdk is required for the frozen runner's QNN type headers, even for CPU tagged checks")
        compiler = shutil.which("g++") or shutil.which("clang++")
        if not compiler:
            p.error("a C++17 compiler is required")
        argv = [compiler, "-std=c++17", "-O2", "-I" + str(a.sdk / "include/QNN"), str(source), "-ldl", "-o", str(binary)]
    else:
        if not a.sdk or not a.ndk:
            p.error("--sdk and --ndk are required for a native build")
        compiler = a.ndk / "toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android26-clang++"
        argv = [str(compiler), "-std=c++17", "-O2", "-I" + str(a.sdk / "include/QNN"),
                str(source), "-ldl", "-static-libstdc++", "-llog", "-Wl,--threads=4", "-o", str(binary)]
    began = time.monotonic()
    with (a.output / "compile.log").open("wb") as log:
        proc = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT, timeout=300, check=False)
        log.flush()
        os.fsync(log.fileno())
    result = {"source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
              "argv": argv, "compile_returncode": proc.returncode, "seconds": time.monotonic() - began}
    if proc.returncode == 0:
        result["binary_sha256"] = hashlib.sha256(binary.read_bytes()).hexdigest()
        if a.tagged:
            test = subprocess.run([str(binary.resolve())], capture_output=True, text=True, timeout=60, check=False)
            (a.output / "test.log").write_text(test.stdout + test.stderr)
            result["test_returncode"] = test.returncode
            result["test_tail"] = test.stdout[-2000:]
    (a.output / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
    raise SystemExit(proc.returncode or result.get("test_returncode", 0))


if __name__ == "__main__":
    main()
