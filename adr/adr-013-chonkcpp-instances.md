# ADR-013 — Independent chonk.cpp workers and model routing

Status — Proposed pending multi-GPU CT acceptance.

## Context

The pinned CUDA launcher selects one GPU per process. Replicas can serve
independent sessions concurrently. A CT may also host different models with
different API names. Both arrangements need predictable storage use, model
selection and failure isolation.

## Decision

Extend [ADR-009](adr-009-chonkcpp.md) with an opt-in list of named workers.
Preserve the singleton when the list is undefined or null. Plan files once
per model reference on one verified mount. Reserve RAM per process. Give
each worker a distinct GPU, port, storage manifest, unit and optional
[supervision](adr-012-runtime-supervision.md).

Put HTTP routing in a separate reusable CT role. Parse bounded OpenAI JSON
to select a model, then use rendezvous hashing or active request counts
within that pool. Buffering only an initial slice of a request could miss
the model field after a long message history. Stream responses immediately.
Never replay a generation automatically. Keep client conversation formats
unchanged.

## Consequences

Workers have independent KV caches and duplicate GPU and host memory costs.
A replica can increase concurrency across sessions. Each request still uses
a single worker. Affinity is best effort during failures. The optional router
adds a service, request buffering and an HTTP hop. A changed routing map
takes the old frontend offline until the new workers pass readiness. Plan
maintenance for topology changes. PVE passthrough and NFS provisioning still
belong to their existing roles.
