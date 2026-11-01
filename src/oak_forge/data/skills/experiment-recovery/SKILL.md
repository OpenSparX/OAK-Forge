---
name: experiment-recovery
description: Recover interrupted accelerator engineering jobs using durable stage evidence, without replaying completed inference or overwriting failed attempts.
---

Determine the last externally completed stage before retrying. Export, deploy,
inference, scorer verification, scoring, packing and archive are separate effects.
An ADB error after native inference does not imply that inference failed.

Persist argv, stdout, stderr and return code before interpreting an external
command's result. Use a new job/lease/nonce directory for a new attempt. Verify
the original output size and SHA before resuming downstream work from it.

If runner ownership is lost, reconcile first. A live orphan is not authorization
to replay or signal a numeric PID. Host process identities include boot and
start time; a remote device requires its own identity and lifecycle evidence.
The current runtime does not establish NPU preemption or native adoption.

For archives, distinguish reusing identical content bytes from reusing an old
execution or score. Each new experiment needs its own producer lineage. Verify
complete bytes and durable storage before deleting a source copy; this product's
archive command itself never deletes the source.
