"""Persistent, single-host NPU experiment jobs; Python standard library only.

The NAS is not a distributed database. All cooperating processes must run on the
pinned host, use this API, and honor its flock. DELETE/FULL SQLite is deliberately
used instead of WAL. NFS/server failure durability remains filesystem-dependent.
"""
from .kernel import Kernel, RuntimeErrorCode, child_process_options, verified_inherited_leases

__all__ = ["Kernel", "RuntimeErrorCode", "child_process_options", "verified_inherited_leases"]
