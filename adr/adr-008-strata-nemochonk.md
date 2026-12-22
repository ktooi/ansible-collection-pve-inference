# ADR-008 — Native Strata serving for NemoChonk Nano

Status — Proposed pending GPU CT validation.

## Context

Mistral distributes Nano with MXFP4 routed experts as sharded safetensors.
Strata can ship two engines named `strata-nemochonk`. The default CUDA
package build selects `ncx` for Strata packs. The native CMake target
accepts the original snapshot and exposes an OpenAI HTTP interface.

## Decision

Build the native target from a verified release commit or validate a supplied
binary. Reuse the common guest account and model artifact roles. Keep the
seven-file snapshot on an existing dedicated mount. Verify a pre-staged
snapshot or fetch missing and damaged files from an explicit HTTP mirror.
Use a separate systemd unit and check the actual context and model ID.

## Consequences

The role is scoped to the pinned Nano model and text chat on one or two
CUDA devices. Operators must check backing storage on the PVE host, select
devices and supply a toolkit or compatible binary. Validate the CUDA build,
512K retrieval, repeated deployment and failure recovery in a CT before
promoting this runtime in the support matrix.
