# ADR-009 — chonk.cpp CUDA deployment

Status — Proposed pending validation in an NVIDIA CT.

## Context

The upstream chonk.cpp CUDA bundle pairs a Python launcher with a patched
llama-server and CUDA libraries. Its CPU MoE profiles put experts in host RAM
and cache a subset on one GPU. A single NemoChonk Nano GGUF can exceed the
physical free space of a thin pool even when the CT reports enough free space.

## Decision

Pin the Linux bundle as a unit. Run the launcher under a dedicated account
from `ct_runtime_common` with an explicit GPU index and VRAM tier. Require a
separate model mount. Check the actual context per slot and model path
through `/props`.

Keep PVE bind provisioning separate from the runtime. Share the NFS client
tasks with guests that can mount NFS directly. Require the configured NFS
source and mode before using a share. Guard CT startup for managed binds
and service startup for all model mounts.

Allow independent control of GGUF transfers and SHA-256 checks. Preserve
`ct_model_artifacts` for verified local downloads. On NFS, stream as the
service account to avoid root ownership changes and CT-local temporary
copies. Stream size-only transfers through the same code to avoid full
checksum reads. Keep the shared artifact role and runtime archive pinned.

## Consequences

Size-only validation cannot detect same-size corruption. Prefer a read-only
share verified by its publisher. An unavailable share can block startup and
hard-mounted reads. The operator must check physical storage on the PVE host. A bundle upgrade
requires reviewing the launcher, device listing, library dependencies and
API contract together. Before promoting support, verify the single-GPU CT,
memory use, long-context retrieval and an unchanged redeployment. Evaluate
MTP separately with its matching draft.
