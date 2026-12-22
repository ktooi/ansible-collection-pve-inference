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
separate model mount, verify the selected GGUF files and use `ct_model_artifacts`
for missing or damaged files. Preserve read-only deployments with pre-staged
weights. Check the actual context per slot and model path through `/props`.

## Consequences

The operator must check physical storage on the PVE host. A bundle upgrade
requires reviewing the launcher, device listing, library dependencies and
API contract together. Before promoting support, verify the single-GPU CT,
memory use, long-context retrieval and an unchanged redeployment. Evaluate
MTP separately with its matching draft.
