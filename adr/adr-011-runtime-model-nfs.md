# ADR-011 — A common NFS declaration for runtime model mounts

Status — Proposed pending validation on a PVE host and NFS client.

## Context

[ADR-009](adr-009-chonkcpp.md) separates the NFS client from PVE bind
provisioning. Runtime-specific variables and a chonk.cpp-only storage play
made it difficult to reuse those components for other model formats.

## Decision

Use one optional `ct_model_nfs` mapping for a CT-visible export. The
[storage play](../playbooks/model_storage.yml) owns PVE bind setup.
Runtime roles call the [NFS client](../roles/model_nfs/README.md) before
using models. By default they only verify a pre-existing mount. Direct
mounts require explicit opt-in. Keep source and mode checks in service
startup paths and derive them from the same declaration.

Keep runtime-specific model paths, integrity policies and acquisition
separate. A Hub cache, an Ollama store and a directory of GGUF files have
different write requirements. Retain the existing chonk.cpp interface.

## Consequences

Local deployments need no new variables. Storage provisioning cannot
silently stop a CT or broaden its mount privileges. Operators must plan
NAS permissions, availability and storage removal. Removing a runtime
declaration does not establish that no other service uses the export.
