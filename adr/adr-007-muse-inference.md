# ADR-007 — Muse Inference model selection

Status — Proposed pending a GPU CT deployment.

## Context

Muse's CUDA wheel ships an ExecuTorch worker. Catalog pulls record an active
export and its serving defaults in per-user state. Passing a catalog ID as
the local model path or pulling as root can leave the service unable to load
the intended export.

## Decision

Use a dedicated runtime role and invoke `ct_runtime_common` with an isolated
account and venv. Reuse shared launcher settings with equivalent meanings.
Run the CUDA probe, catalog pull and service under the same identity with the
same GPU visibility. For catalog models, preserve upstream selection and
compare its contents across pulls. For local programs, explicitly configure
the model path and tokenizer profile. Reuse `ct_model_artifacts` for optional
checksum-pinned files. Keep download credentials out of service configuration.

## Consequences

Each independent catalog selection needs a separate service home. Package
updates require checking Muse's catalog, saved selection format, pull output
and TOML parser. Validate GPU visibility, model loading, actual chat and vision
requests, switching cached variants, and a second unchanged deployment on a
target CT before promoting the support matrix entry.
