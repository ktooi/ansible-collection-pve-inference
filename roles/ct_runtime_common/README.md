# Role: ct_runtime_common

## Purpose
Prepare shared runtime foundation inside CT.

Supported CT distributions: Debian 12/13, Ubuntu 22.04/24.04 LTS, and RHEL/AlmaLinux/Rocky/Oracle Linux 9/10.

## Usage
```yaml
- hosts: ct_targets
  become: true
  roles:
    - role: ktooi.pve_inference.ct_runtime_common
```

## Variables

| Variable | Description | Default | Allowed values |
|---|---|---|---|
| `ct_runtime_common_user` | Runtime OS user | `infer` | Valid Linux username |
| `ct_runtime_common_group` | Runtime OS group | `infer` | Valid Linux group |
| `ct_runtime_common_home` | Runtime user home | `/opt/inference` | Absolute path |
| `ct_runtime_common_venv` | Python virtualenv path | `/opt/inference/venv` | Absolute path |
| `ct_runtime_common_create_venv` | Create the runtime's Python virtualenv | `true` | YAML boolean |
| `ct_runtime_common_disable_pam_systemd` | Comment out `pam_systemd.so` session rules on Debian and Ubuntu CTs | `false` | YAML boolean |
| `ct_runtime_common_packages` | Base packages in CT | `['python3','python3-venv','python3-pip','curl','git']` | Package name list |
| `ct_runtime_common_directories` | Directories to create | `['/opt/inference','/opt/inference/bin','/var/log/inference','/var/cache/inference']` | Absolute path list |
| `ct_runtime_common_apt_cache_valid_time` | Debian apt cache validity (seconds) | `3600` | Integer `>=0` |

Native executables such as `sd-server` can set
`ct_runtime_common_create_venv: false` while reusing the account and directory
preparation. Existing callers keep venv creation enabled by default. Disabling
creation neither deletes an existing venv nor changes the configured package
list; override `ct_runtime_common_packages` for a native runtime's prerequisites.
Python required by Ansible modules is independent of the runtime venv.

## Optional pam_systemd workaround

Use this only for CTs where session registration with `systemd-logind` causes
login delays or errors. It affects all new sessions using
`/etc/pam.d/common-session` in that CT. Users may lose `XDG_RUNTIME_DIR` and
access to `systemctl --user`. Keep a PVE console available and verify a second
SSH login before closing the first session.

Set this in `inventory/host_vars/ct-vllm.yml` for one CT, or in
`inventory/group_vars/ct_targets.yml` for all affected inference CTs.

```yaml
ct_runtime_common_disable_pam_systemd: true
```

All runtime playbooks apply this setting during common setup. With the
collection installed and SSH working, preview the change on one existing CT.
Review the diff before running the second command to apply it.

```bash
ansible-playbook -i inventory/ ktooi.pve_inference.ct_pam_systemd --limit ct-vllm --check --diff
ansible-playbook -i inventory/ ktooi.pve_inference.ct_pam_systemd --limit ct-vllm
```

The role skips missing files, symlinks and other distributions. It backs up
the file alongside the original on each change. Set the variable to `false`
and rerun to restore only the lines the role marked. Existing manual comments
remain untouched. If a PAM package update regenerates the file, check the
diff again. The standalone playbook leaves runtime services running.

## Troubleshooting

If Debian package install fails with `404 Not Found`, cached apt metadata is usually stale.
This role now refreshes apt cache before install and retries once with a forced refresh.
You can lower `ct_runtime_common_apt_cache_valid_time` if your mirror changes frequently.
