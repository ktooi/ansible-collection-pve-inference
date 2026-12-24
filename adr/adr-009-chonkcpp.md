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

## Direct NFS mount permissions

A privileged LXC guest can receive EACCES from its AppArmor policy before
sending an NFS request. The mount helper may report a server denial.
Keep diagnostics local to the client. Require a matching audit event to
attribute a failure to AppArmor and otherwise direct operators to host logs.

For trusted privileged guests, opt in to the PVE [mount feature](https://pve.proxmox.com/pve-docs/pct.1.html)
in `ct_instance`. PVE [generates](https://github.com/proxmox/pve-container/blob/master/src/PVE/LXC.pm)
a `mount fstype=nfs,` rule from `mount=nfs`. This is the filesystem type
used by the client role even with NFS 4.1. Explicit AppArmor profiles
override generation. Keep the generated restrictions, preserve other
features and require a separate restart decision. The guest role must
never change the host policy.

This grants a filesystem type to the CT. It cannot restrict the server,
export or read-only mode. Prefer a host bind when that scope is too broad
or when the guest is unprivileged. A failed NFS client can block host I/O.
