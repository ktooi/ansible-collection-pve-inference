# ADR-010 — LightX2V RelayVSR task service

Status — Proposed pending GPU CT deployment.

## Context

RelayVSR processes a video on the server and returns a task ID. Each native
scale needs its own pair of checkpoints. The upstream LightX2V 0.6.1 package
metadata still says 0.5.0. Its Prometheus listener ignores the API bind host.

## Decision

Pin the source commit, use a root-owned virtual environment and run the
upstream API as a dedicated CT user. Constrain its separate metrics listener
to loopback. Select the runner, filenames and hashes together by native scale.
Use the shared artifact role for managed downloads and the upstream header
checks before service startup. Verify runtime identity through the service
metadata API. Keep video processing out of routine deployment checks.

## Consequences

Only the RelayVSR task and its one- and two-GPU profiles are in scope.
Recheck the launcher integration, header validation and API fields when
upgrading. Before promoting support, test an unchanged deployment, GPU
memory on each rank, video dimensions, audio muxing and retrieval of real
results. Monitor output storage and restrict access to trusted clients.
