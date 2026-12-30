# ADR-015 — Opt-in shared chonk.cpp host experts

Status — Proposed pending Linux CUDA acceptance.

## Context

[ADR-013](adr-013-chonkcpp-instances.md) isolates sessions in independent
processes. Copying pinned expert buffers for each replica makes RAM grow with
the number of workers. Operators also want independent models on overlapping
sets of GPUs.

## Decision

Keep the existing upstream bundle and placement policy by default. Accept a
trusted controller-built Linux bundle with a pinned fork revision and SHA-256.
Keep compilation, source retrieval and the CUDA toolkit outside the guest.

Use one verified immutable set of GGUF files per model reference. The fork
maps the same host expert pages in multiple processes. Count the target and
its shards once per shared reference and backing type. Budget private memory for each
worker, draft and auxiliary table. Start workers sequentially and inspect
each worker's mapping and registration result before advancing.

Allow explicit memfd sharing for trusted replicas under one UID. Copy the
expert ranges once and require CUDA registration and in-graph MoE fills.
GGUF mappings remain read-only. The size-sealed copy permits writes, so
auto mode never selects this trust model.

Allow GPU reuse with the fork only when every co-located worker declares a
positive automatic-fit budget, with compatible tiers and a total within both
the tier and device capacity. Preserve independent processes, routing,
watchdogs, KV state and GPU caches.

## Consequences

The budget guides cache sizing. External loads and allocation spikes can
still cause OOMs. Pageable mappings may slow inference. Verify PSS, cgroup
usage, latency and completions on the target filesystem and driver. Keep
live model files immutable. Retire old workers before replacing a model on
a memory-constrained system. Rolling back to upstream requires distinct
GPUs and enough RAM for the original per-process weight storage.
