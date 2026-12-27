# ADR-012 — Shared startup checks and worker recovery

Status — Proposed pending validation on GPU guests.

## Context

A CT can start with missing GPU mounts. A runtime can also lose its engine
while the API process remains alive. Process exit handling, CUDA startup
checks and ongoing worker health checks address different failures.
Muse and Strata had nearly identical timer implementations.

## Decision

Use [ct_runtime_supervision](../roles/ct_runtime_supervision/README.md) for
per-service CUDA checks and systemd health timers. Each runtime supplies its
device selection, health profile and compatibility defaults. The common
role validates the policy and owns retry deadlines, start limits, probe
isolation, failure accounting and cleanup. Keep deployment readiness,
model-specific checks, credentials and process launch with the runtime.

Append a systemd drop-in so existing storage checks keep their order.
Require the selected devices in the service environment. Request a restart
only for a continuously unhealthy, still-running activation. Do not change
the PVE host, CT lifecycle or assignment of GPUs.

## Consequences

Existing Muse and Strata installations retain their timer names and policy
defaults. Other services can adopt each feature independently. A new runtime
needs a tested health endpoint and a CUDA selection rule before it can
participate. The guest cannot repair a missing host device or guarantee that
the model fits in VRAM.
