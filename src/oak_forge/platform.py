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


# --- NVIDIA GPU inventory (backend cuda-gpu) -----------------------------------------

GPU_FIELDS = ("index", "uuid", "name", "driver_version", "compute_cap", "memory.total", "memory.used", "memory.free")


def _run(argv, receipt):
    """Run one read-only nvidia-smi query and keep its full output in the receipt."""
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
    receipt["commands"].append({"argv": argv, "returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr})
    if proc.returncode:
        raise ValueError("%s failed (exit %d): %s" % (" ".join(argv), proc.returncode, proc.stderr.strip()[-300:]))
    return proc.stdout


def _rows(text):
    return [[cell.strip() for cell in line.split(",")] for line in text.splitlines() if line.strip()]


def _chosen(gpus, gpu):
    """The GPU named by --gpu, else by CUDA_VISIBLE_DEVICES (its first entry), else the only one."""
    import os
    wanted = gpu if gpu is not None else (os.environ.get("CUDA_VISIBLE_DEVICES") or "").split(",")[0].strip() or None
    if wanted is None:
        if len(gpus) != 1:
            raise ValueError("%d GPUs are visible: name one with --gpu or CUDA_VISIBLE_DEVICES" % len(gpus))
        return gpus[0]
    found = [row for row in gpus if wanted in (row["index"], row["uuid"])]
    if len(found) != 1:
        raise ValueError("no GPU with index or UUID %s" % wanted)
    return found[0]


def cuda(output, gpu=None, task=None, nvidia_smi="nvidia-smi"):
    """Inventory one NVIDIA GPU with nvidia-smi and write it as a phase measurement.

    The measurement carries the cuda-gpu adapter's identity (soc_model = product name, sdk_version =
    the driver's CUDA version, compute_capability), the GPU's UUID and driver, its memory, and every
    compute process on it (foreign_processes; the adapter requires none). The raw nvidia-smi output
    is saved next to `output` as the evidence file. With a task, measurement_source and protocol_sha256
    are filled in, so the inventory tool can be this command alone."""
    from .runtime.kernel import atomic_json, digest, sha
    output = Path(output).resolve()
    evidence = output.with_name(output.stem + "-nvidia-smi.json")
    receipt = {"probe": "nvidia-smi", "at": time.time(), "commands": []}
    try:
        gpus = [dict(zip(GPU_FIELDS, row)) for row in _rows(_run(
            [nvidia_smi, "--query-gpu=" + ",".join(GPU_FIELDS), "--format=csv,noheader,nounits"], receipt))]
        chosen = _chosen(gpus, gpu)
        apps = _rows(_run([nvidia_smi, "--query-compute-apps=gpu_uuid,pid,used_memory", "--format=csv,noheader,nounits"],
                          receipt))
        header = _run([nvidia_smi], receipt)
    finally:
        atomic_json(evidence, receipt)
    import re
    version = re.search(r"CUDA Version:\s*([0-9.]+)", header)
    number = lambda text: int(float(text)) if text.replace(".", "", 1).isdigit() else None
    value = {"backend": "cuda-gpu", "soc_model": chosen["name"], "sdk_version": version.group(1) if version else None,
             "compute_capability": chosen["compute_cap"], "gpu_uuid": chosen["uuid"], "gpu_index": number(chosen["index"]),
             "driver_version": chosen["driver_version"], "memory_total_mib": number(chosen["memory.total"]),
             "memory_used_mib": number(chosen["memory.used"]), "memory_free_mib": number(chosen["memory.free"]),
             "foreign_processes": [{"pid": number(row[1]), "used_memory_mib": number(row[2])}
                                   for row in apps if len(row) >= 3 and row[0] == chosen["uuid"]],
             "evidence": [{"path": str(evidence), "sha256": digest(evidence)}]}
    if task is not None:
        frozen = json.loads(Path(task).read_text())
        value.update(measurement_source=frozen["scope"], protocol_sha256=sha(frozen["measurement_protocol"]))
    atomic_json(output, value)
    return value
