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
            "python": platform.python_version(), "platform": platform.system(),
            "sqlite": sqlite3.sqlite_version,
            "scope": "Local API prerequisites only; filesystem durability, providers and devices are not probed",
            "portable_commands": ["init", "plan", "context", "skills", "accept", "doctor"]}
