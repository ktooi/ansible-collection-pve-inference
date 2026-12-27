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

Keep Nano as the default family and the release's two Unsloth UD-Q4_K_XL
shards as the default Qwen4 selection. Allow an explicit custom Qwen4 file
list through inventory. Require the complete numbered set because the loader
discovers siblings from the first filename. Validate the compiled geometry
and locate the PLE table in the selected files before changing the service
configuration. Prepare maps locally so weights can remain on read-only storage.
Verify existing files by default. Require sizes and SHA-256 for mirror downloads
to retain the storage budget and integrity checks.

Check selected GPU ordinals at deployment and on every service start. Bound
the device wait and systemd retries. Retain engine stderr separately from
the API log. Use a per-service timer to detect a failed worker even when
the API process stays up. Leave inactive and rate-limited services alone.

Use the upstream Python server for Qwen4 and for Nano when authentication
is requested. Standalone Nano serves unauthenticated HTTP and handles one
request at a time. Its watchdog tolerates response timeouts during generation.

## Consequences

The role serves text chat on one or two CUDA GPUs for Nano and up to four
for Qwen4. Operators must check backing storage, choose devices and supply
a toolkit or compatible binary. A new family needs an explicit profile.
Validate memory use, 512K retrieval and recovery in a CT before promoting
either profile in the support matrix.
