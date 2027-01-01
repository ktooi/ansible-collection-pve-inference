# ADR-015 Shared host experts and load-aware placement

## Context

[ADR-013](adr-013-chonkcpp-instances.md) defaults to independent workers.
Private pinned weights scale with replica count. Hashing a handful of
agent sessions can send them to a busy worker while another is idle.

## Decision

Keep upstream defaults. Opt into a revision-pinned Linux CUDA build on
a trusted builder, verify the bundle and weights, then start one process
per GPU. For memfd workers, estimate one host target allocation per model
reference and private overhead per worker. Verify CUDA registration and
in-graph groups on each worker. Compare live mapping device and inode
pairs within and across models to catch accidental private copies.

Offer an optional routing strategy that records the least busy healthy
worker for each new model and session pair. Keep assignments in a
bounded in-memory table with idle expiry. Check the full frontend catalog
once the workers are ready.

## Consequences

Replicas must trust each other and use a common UID and network namespace.
The GGUF must stay immutable. The memfd itself is writable. This saves host
memory while preserving private GPU caches and host bandwidth demands.
On failure the next request can move within the pool. Clients retain full
conversation history. No automatic replay or KV migration occurs.
