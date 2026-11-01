# Gemma3 1B / V81 native reference

`qnn_runner_c2.cpp` is the unchanged model-specific C2 native source. It includes
the canonical 32-token prefill checkpoint and bounded tail-replay repair. It is
not a general arbitrary-model QNN runner. Legacy B/C2 labels in flags and logs
are preserved to keep this historical source byte-identical.

`tagged_cache.cpp` is the CPU-only tagged-cache simulator used for public layout
and state-copy checks. It uses synthetic values, not Gemma or QNN inference.
It includes the native source to exercise its actual copy routines, so QNN SDK
type headers are required even though it runs only on CPU. Its include filename
is the only change from the historical tagged test source.

```bash
# CPU synthetic tagged-cache checks (C++17 compiler and QNN headers required)
python build.py --tagged --sdk /path/to/qairt --output /tmp/forge-tagged-reference

# Android ARM64 native build; supply your own compatible legal SDK and NDK
python build.py --sdk /path/to/qairt --ndk /path/to/android-ndk \
  --output /data/forge/native-build
```

The second command compiles only. No SDK headers, libraries, context, embeddings,
tokenizer or model weights are redistributed. Historical C2 used QAIRT
2.49.0.260730 and NDK r27c. Check ABI/SDK compatibility yourself before deployment.
A different SDK build is a new candidate; historical acceptance does not carry
over. The release packaging does not deploy or run the reference on a board.

Historical C2 validation covers segmented prefill then AR1 generation with reset
per RPC and 1024 total context. It does not establish persistent cross-RPC chat
or generate-then-append correctness. Full model reports and raw tensors remain
in the internal experiment archive; only whitelisted summaries and hashes ship.
