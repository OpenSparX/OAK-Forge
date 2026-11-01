---
name: npu-inference
description: Port and optimize model inference on a configured NPU, including export, graph compilation, native deployment and KV state validation.
---

Start with the target's measured identity and SDK/runtime compatibility. A board
nickname is not a SoC revision. Read local platform configuration; confirm HTP or
equivalent accelerator version from real runtime evidence.

Establish an accepted floating-point path before spending the budget on PTQ/QAT
when no accepted baseline exists. Keep tokenizer, special tokens, masks,
position IDs, RoPE and KV layout explicit. Borrow another model's method only
after checking its input/output contract.

For prefill/decode optimization, test full versus segmented execution across
partial blocks and context/window boundaries before freezing. Batching can alter
state even when inputs match. Checkpoints and bounded replay must execute the
actual segments, and request timing must include replay/copy overhead. A prefill
equivalence result does not establish append-after-generation or persistent chat.

Use registered commands and resource leases for compilation, board inference and
transfers. Preserve the first failing logs and exact source/ELF/model identities.
Treat full decoder and vocabulary-head accelerator placement as an acceptance
item; a successful process exit alone does not establish NPU execution.

Record native resident timing separately from cold initialization and the text,
transport and service path. Report process RSS as process RSS, without inferring
DSP or total device memory. Return evidence paths and remaining scope to the
controller; acceptance belongs to the configured evaluator.
