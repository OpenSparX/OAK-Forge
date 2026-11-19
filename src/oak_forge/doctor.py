"""Local prerequisite inspection without credentials, network or device access."""
import os
import platform
import sqlite3
import sys


def inspect():
    linux = sys.platform == "linux"
    checks = {"python_3_10_or_newer": sys.version_info >= (3, 10),
              "linux_proc": linux and os.path.isfile("/proc/self/stat"),
              "pidfd": hasattr(os, "pidfd_open"), "fork_hooks": hasattr(os, "register_at_fork")}
    return {"execution_ready": all(checks.values()), "checks": checks,
            "missing": [name for name, ready in checks.items() if not ready],
            "python": platform.python_version(), "platform": platform.system(),
            "sqlite": sqlite3.sqlite_version,
            "role": "this interpreter as the coordinator host: the one that runs infra run and jobs run",
            # A build without pidfd cannot stop an owned process group without risking PID
            # reuse, so the coordinator requires it. Stages are separate processes and do not:
            # pointing a stage at another interpreter is the supported way to use one.
            "worker_interpreters": "A stage may name any interpreter by absolute path in its tool argv, "
                                   "including a build this check rejects; only the coordinator host is tested here",
            "scope": "Local API prerequisites only; filesystem durability, providers and devices are not probed",
            "portable_commands": ["init", "plan", "context", "skills", "accept", "doctor"]}
