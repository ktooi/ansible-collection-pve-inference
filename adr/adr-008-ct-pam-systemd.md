# ADR-008 — Optional pam_systemd configuration for inference CTs

Status — Proposed

## Context

Session registration with systemd-logind can delay logins in some CTs.
The PAM session stack affects all users of the CT, including users who rely
on a systemd user manager.

## Decision

Keep pam_systemd enabled where present by default. Let operators opt in per
CT or inventory group through `ct_runtime_common`. The runtime playbooks and
the standalone PAM playbook share the same tasks. Limit edits to regular
`/etc/pam.d/common-session` files on Debian and Ubuntu. Mark every rule the
role comments out so rollback preserves local administrator choices.

## Consequences

Operators can change login behavior independently of model deployment.
The CT must already be reachable by Ansible. Package updates that regenerate
the PAM stack may require reapplying the setting.
