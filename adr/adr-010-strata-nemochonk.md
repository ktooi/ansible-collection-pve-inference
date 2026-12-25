# ADR-010 — Strata serving profiles for CUDA guests

Status — Proposed pending GPU CT validation.

## Context

Mistral distributes Nano with MXFP4 routed experts as sharded safetensors.
Strata can ship two engines named `strata-nemochonk`. The default CUDA
package build selects `ncx` for Strata packs. The native CMake target
accepts the original snapshot and exposes an OpenAI HTTP interface.

Qwen4 35B-A3B GGUF uses the main `strata` engine compiled for `q4_lite`.
It requires a local tokenizer, weight maps, an expert profile and the
release's Python API server. The engine and HTTP server have separate CLIs.

## Decision

Select a supported pair of model family and format. Keep the account, GPU
preflight, dedicated mount, shared NFS integration, artifact verification,
systemd lifecycle and OpenAI checks common. Each profile selects its build
target, manifest, preparation steps, launch settings and health fields.

Default to the existing Nano profile. Pin Qwen4 to the two Unsloth
UD-Q4_K_XL shards identified by the upstream release. Prepare Qwen4 maps
locally with the upstream direct loader so weights can remain on read-only
storage. Verify existing files by default and always check downloaded bytes.

## Consequences

The role serves text chat on one or two CUDA GPUs for Nano and up to four
for Qwen4. Operators must check backing storage, choose devices and supply
a toolkit or compatible binary. A new family needs an explicit profile.
Validate memory use, 512K retrieval and recovery in a CT before promoting
either profile in the support matrix.
