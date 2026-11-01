"""Explicit, read-only Android inventory with durable command receipts."""
import json
from pathlib import Path
import subprocess
import time


def probe(adb: str, serial: str, output: str) -> dict:
    if not Path(adb).is_absolute() or not serial:
        raise ValueError("absolute adb path and explicit device serial required")
    argv = [adb, "-s", serial, "shell", "getprop"]
    started = time.monotonic()
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    receipt = {"argv": argv, "returncode": proc.returncode,
               "stdout": proc.stdout, "stderr": proc.stderr,
               "elapsed_s": time.monotonic() - started}
    from .runtime.kernel import atomic_json
    atomic_json(Path(output).resolve(), receipt)
    if proc.returncode:
        raise ValueError("device inventory failed; inspect saved receipt")
    values = {}
    for line in proc.stdout.splitlines():
        if line.startswith("[") and "]: [" in line:
            key, value = line[1:].split("]: [", 1)
            values[key] = value.removesuffix("]")
    return {"serial": serial, "soc_model": values.get("ro.soc.model"),
            "android_release": values.get("ro.build.version.release"),
            "hardware": values.get("ro.hardware"), "receipt": output,
            "HTP_version": "confirm from SDK/runtime execution profile separately"}
