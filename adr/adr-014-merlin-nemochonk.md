# ADR-014 — One Merlin server for four GPUs

Status — Proposed pending GPU guest validation.

## Context

Independent CPU-offloaded replicas can pin a copy of expert weights in host
RAM per worker. Merlin publishes a vLLM fork with a four-card NemoChonk
profile and a specific wheel, dependency lock and FlashInfer patch.

## Decision

Keep Merlin in a separate runtime role with a versioned checkout and
environment. Serve the official Mistral checkpoint via one TP2 × PP2 server
with expert parallelism. Default to the no-P2P profile. Require an explicit
opt-in for P2P and leave host qualification to the operator. Reuse the common
PAM, model storage, CUDA probe and HTTP watchdog roles. Separate installation
and serving accounts and default to a loopback listener.

## Consequences

Clients share one scheduler and a common KV budget. The service needs four
available GPUs together. The configured sequence count and context limit
require independent capacity testing. Requalify the release, wheel, uv,
model pins and launch flags together when upgrading. The stock vLLM role and
existing guests retain their current behavior.
