# Role: ct_instance

## Purpose
Manage Proxmox CT lifecycle and host-side passthrough configuration.

## Controller prerequisites

Use ansible-core >=2.17 and community.proxmox >=1.6.0. The latter is an install
dependency in `galaxy.yml` and requires that Ansible minimum.

The Proxmox API task runs on `localhost` through delegation. Install
`proxmoxer >=2.0` and `requests` in the controller Python environment used by
that task, normally the venv running `ansible-playbook`:

```bash
python -m pip install 'proxmoxer>=2.0' requests
python -c 'import sys, proxmoxer, requests; print(sys.executable); print("Proxmox dependencies OK")'
```

The Collection also provides [requirements-controller.txt](../../requirements-controller.txt).
Collection installation does not install these Python packages. If the module
reports an import failure, use the interpreter path shown in that error with
`-m pip`; installing packages on PVE or inside a CT will not fix a controller
import failure. NVIDIA discovery and `pct` commands still run on the PVE host.

## Usage
```yaml
- hosts: pve_hosts
  gather_facts: false
  roles:
    - role: ktooi.pve_inference.ct_instance
```

## Flow
```mermaid
flowchart TD
    A[Input vars] --> B[community.proxmox.proxmox]
    B --> C{state}
    C -->|present| D[Create/Update CT]
    C -->|absent| E[Remove CT]
```

## Variables

| Variable | Description | Default | Allowed values |
|---|---|---|---|
| `ct_instance_api_host` | Proxmox API host/IP | `{{ inventory_hostname }}` | Valid hostname/IP |
| `ct_instance_api_user` | Proxmox API user | `root@pam` | Valid PVE API user |
| `ct_instance_api_token_id` | API token name (preferred) or legacy `<user>!<token_name>` | `""` | `ci-token` (preferred), or `<user>!<token_name>` |
| `ct_instance_api_token_secret` | API token secret | `""` | Token secret string |
| `ct_instance_validate_certs` | Validate HTTPS cert for Proxmox API | `false` | `true` / `false` |
| `ct_instance_password` | Initial CT root password (optional) | `""` | Non-empty string (prefer vault) |
| `ct_instance_pubkey` | Initial CT root public key (optional) | `""` | SSH public key line |
| `ct_instance_node` | Target node name | `pve` | Existing node name |
| `ct_instance_storage` | Storage ID for CT root disk (`disk` parameter) | `local-lvm` | Existing storage ID |
| `ct_instance_ostemplate` | CT template path | `local:vztmpl/debian-12-standard_12.0-1_amd64.tar.zst` | Existing template path |
| `ct_instance_vmid` | CT VMID | `100` | Positive integer |
| `ct_instance_hostname` | CT hostname | `ct-infer` | Valid hostname |
| `ct_instance_cores` | vCPU cores | `8` | Integer `>=1` |
| `ct_instance_memory` | Memory (MiB) | `32768` | Integer `>=512` |
| `ct_instance_swap` | Swap (MiB) | `8192` | Integer `>=0` |
| `ct_instance_rootfs_size` | Root disk size (GiB logical; passed as `disk: <storage>:<size>`) | `128` | Integer `>=8` |
| `ct_instance_netif` | CT network map | `{'net0':'name=eth0,bridge=vmbr0,ip=dhcp'}` | Proxmox netif map |
| `ct_instance_onboot` | Start on host boot | `true` | `true` / `false` |
| `ct_instance_unprivileged` | Unprivileged CT mode | `false` | `true` / `false` |
| `ct_instance_features` | Proxmox CT features (`map` or `list`) (applied only for unprivileged CT, or when `ct_instance_api_user` is `root@pam`) | `{'nesting': 0}` | Feature map (`{nesting: 1}`) or list (`['nesting=1']`) |
| `ct_instance_allow_nfs_mount` | Add NFS to the privileged CT's PVE mount feature | `false` | YAML boolean |
| `ct_instance_restart_on_nfs_mount_change` | Reboot a running CT for a pending NFS permission | `false` | YAML boolean |
| `ct_instance_mounts` | Mount points map | `{}` | Proxmox mounts map |
| `ct_instance_timeout` | Proxmox task wait timeout (seconds) | `600` | Integer `>=30` |
| `ct_instance_treat_timeout_as_existing_ct` | On create-time timeout, continue only when the returned UPID confirms successful completion (`OK`/`WARN*`) and `pct status <vmid>` verifies a local CT | `true` | `true` / `false` |
| `ct_instance_enable_nvidia_passthrough` | Manage NVIDIA device passthrough entries in `/etc/pve/lxc/<vmid>.conf` | `false` | `true` / `false` |
| `ct_instance_restart_on_nvidia_passthrough_change` | Restart CT when passthrough block changes | `true` | `true` / `false` |
| `ct_instance_nvidia_gpus` | Host GPU device nodes exposed to this CT | `null` | `all`, non-empty list of unique non-negative integers, or `null` |
| `ct_instance_nvidia_passthrough_block` | Complete raw override; non-empty values bypass automatic device discovery and feature flags | `""` (automatic generation) | Multiline LXC config text |
| `ct_instance_nvidia_bind_driver_libraries` | Include file-level binds for `libcuda.so.1`/`libnvidia-ml.so.1` in managed NVIDIA passthrough block | `true` | `true` / `false` |
| `ct_instance_nvidia_bind_nvidia_smi` | Read-only bind of the host `nvidia-smi` executable into CT `/usr/bin/nvidia-smi` | `false` | `true` / `false` |
| `ct_instance_host_nvidia_smi_path` | Host executable used by the optional `nvidia-smi` bind | `/usr/bin/nvidia-smi` | Absolute executable path |
| `ct_instance_nvidia_mount_host_cuda_toolkit` | Bind-mount host CUDA toolkit directory into CT in managed NVIDIA passthrough block | `false` | `true` / `false` |
| `ct_instance_host_cuda_toolkit_path` | Host toolkit path used when `ct_instance_nvidia_mount_host_cuda_toolkit=true` | `/usr/local/cuda` | Absolute path |
| `ct_instance_nvidia_mount_host_cuda_toolkit_into_nvidia_prefix` | Also bind-mount host CUDA toolkit into CT `/usr/local/nvidia` path to satisfy runtimes that resolve nvcc/toolkit under that prefix | `true` | `true` / `false` |
| `ct_instance_state` | Desired CT state | `present` | `present` / `absent` / module-supported states |


## Note on vLLM and privileged mode
`ct_instance_unprivileged: false` is **not** a hard requirement for vLLM.
In this collection, vLLM readiness is validated by GPU visibility checks inside CT (for example `/dev/nvidia*`, `libcuda.so.1`, and `torch.cuda`), not by privileged mode itself.


> For vLLM on CUDA inside CT, enabling `ct_instance_enable_nvidia_passthrough` is typically required.


> An existing-CT error is accepted only after `pct status <vmid>` verifies a local LXC CT on the SSH target. A message that a VMID already exists is not sufficient: VMIDs are shared by QEMU VMs and CTs across the cluster.


> The API call sets `update: false` so existing CTs retain their creation-time settings. Host-side NVIDIA passthrough is managed separately.
>
> Timeout recovery requires a returned UPID, a readable task result with `status=stopped` and `exitstatus=OK` or `WARN*`, and a verified local CT. Running, failed, missing, or unreadable task results stop recovery. Both legacy `creating VM` and newer `creation of VM` timeout messages are recognized.
> Also, passthrough restart logic tolerates `pct stop` returning `CT <vmid> not running`.

> Automatic passthrough inspects actual character-device major/minor numbers, including UVM and capability devices. Rerun this role after driver updates, device changes, or a reboot that changes those numbers. If the managed block changes, the existing CT restart option applies.


> Host-CUDA recommendation: for CT runtimes that require `${CUDA_HOME}/bin/nvcc`, set `ct_instance_nvidia_mount_host_cuda_toolkit=true` and `ct_instance_host_cuda_toolkit_path` to a real host toolkit path. Provide matching NVIDIA driver userspace through host binds or CT-managed packages. A toolkit mount alone does not provide `nvidia-smi` or the complete driver userspace.

## Host NVIDIA userspace bindings

For CTs using host driver libraries and a host-mounted toolkit, the creation
variables can also expose the matching host executable:

```yaml
ct_instance_nvidia_bind_driver_libraries: true
ct_instance_nvidia_bind_nvidia_smi: true
ct_instance_host_nvidia_smi_path: /usr/bin/nvidia-smi
```

The executable bind is opt-in, validated as a regular executable host file,
and read-only inside the CT. The CT must provide its shared-library dependencies
and a compatible userspace ABI. Driver libraries and this executable must match
the host driver; additional libraries required by the model runtime still need
to be available. CUDA Toolkit files and driver userspace have separate purposes.

Rerun the CT creation playbook after enabling the flag. The existing managed-block
restart policy applies. CT-side NVIDIA package installation can conflict with
file binds; use CT-managed compatible userspace with both file-bind flags disabled,
or keep CT-side NVIDIA package management disabled in host-userspace mode.
The complete raw passthrough override still bypasses these automatic flags and
host-file validation. Disabled passthrough and absent CTs skip the check.

## Creation appears to wait without progress

The API module waits for creation to complete without streaming the PVE task
log. The default operation timeout is 600 seconds. On PVE, inspect the relevant
task and its result:

```bash
pvenode task list --vmid 102 --source all --limit 5
pvenode task status 'UPID:REPLACE_WITH_CREATION_TASK_ID'
pvenode task log 'UPID:REPLACE_WITH_CREATION_TASK_ID'
```

Replace the example VMID and UPID with the actual values. A CT configuration
file or `pct status` reporting `stopped` does not establish whether creation
succeeded; use the creation task's `status` and `exitstatus`.

This role calls `community.proxmox.proxmox` directly and declares
`community.proxmox >=1.6.0` as a Collection dependency. That implementation
accepts `WARN*` task results as successful completion. Older Proxmox module
implementations may wait until timeout for a warning-completed creation.
Thin-pool warnings alone do not prove a failed create. Increase the timeout
only after verifying the task is still running and making progress.

## VMID conflicts and target-node checks

With NVIDIA passthrough enabled, the role checks `/etc/pve/local` before lifecycle
changes and requires its node name to match `ct_instance_node`. It rejects a
local QEMU configuration at `/etc/pve/qemu-server/<vmid>.conf` before calling the
API. Before writing passthrough settings, it also requires an existing local
LXC configuration at `/etc/pve/lxc/<vmid>.conf`.

For example, an API error saying `VM 121 already exists` together with a missing
`/etc/pve/lxc/121.conf` can mean VMID 121 belongs to a QEMU VM.

On the PVE host, inspect the allocation and obtain an unused ID candidate:

```bash
pvesh get /cluster/resources --type vm
pvesh get /cluster/nextid
```

Set `ct_instance_vmid` in the CT's creation file to an unused cluster-wide ID
before creating a new CT. The candidate is not reserved by querying it.
When managing an existing CT, use its actual VMID and align the API destination,
`ct_instance_node`, and inventory SSH destination with that CT's node and cluster.
Fallback state is reset for each role invocation so one CT's recovery cannot
suppress another CT's lifecycle failure.

## Select or share NVIDIA GPUs

To expose every available GPU to a CT:

```yaml
ct_instance_enable_nvidia_passthrough: true
ct_instance_nvidia_gpus: all
```

Set the same selection for multiple CTs to share those GPUs. For example, STT and
image-generation CTs can both use `all`. For a subset, use `[0, 2]`. Numbers refer
to host device names (`/dev/nvidia0`, `/dev/nvidia2`), not container-local CUDA
ordinals. They do not set `CUDA_VISIBLE_DEVICES` or model parallelism.

The default `null` preserves the legacy GPU 0/1 selection, including only those
nodes that exist as character devices. It does not automatically expose additional
GPUs. Explicit lists must contain valid, available device numbers; missing GPUs,
empty/duplicate lists, negative numbers, booleans, and numeric strings fail before
CT lifecycle changes. `all` requires at least one available GPU.

The role also requires `/dev/nvidiactl` and `/dev/nvidia-uvm`, includes existing
modeset/UVM-tools/capability devices, and generates exact cgroup major/minor rules
without GPU-major wildcards. Prepare the host driver and device nodes first with
`host_nvidia_gpu`. The read-only discovery module supports check mode.

Automatic generation retains the driver-library and host-toolkit flags above.
For a complete custom configuration, set `ct_instance_nvidia_passthrough_block`
to a non-empty string. That block is used directly: GPU selection, discovery,
and automatic library/toolkit entries are skipped. Restore an empty string to
return to automatic generation.

Only the marked `ANSIBLE MANAGED NVIDIA PASSTHROUGH` block is replaced. Existing
unmanaged GPU mounts or wildcard permissions can still expose other devices.
Disabling passthrough skips management; it does not remove an existing block.

Sharing does not reserve GPUs, impose CT VRAM quotas, or schedule inference.
Keep per-model memory budgets and parallelism in the runtime configuration.
See [the shared STT/image example](../../examples/shared-nvidia/README.md) for
separate CT definitions and runtime host variables.

## NFS bind for an existing CT

The [shared model storage play](../../playbooks/model_storage.yml)
invokes `tasks_from: model_nfs` on one PVE node. The normal CT lifecycle play
does not run these tasks. Supply an explicit integer `ct_instance_model_vmid`,
a free `ct_instance_model_slot` such as `mp1` and a dedicated
`ct_instance_model_host_path` under `/mnt/`. The play maps [`ct_model_nfs`](../../examples/model-nfs/README.md) to the [NFS client](../model_nfs/README.md) and guest target.
It never stops or starts the CT. Adding a new slot requires a stopped CT.
The PVE service drop-in blocks startup when the export is missing or incorrect.
See the [setup and removal instructions](../../examples/chonkcpp/README.md).

## Direct NFS mounts in a privileged CT

Use a PVE bind for unprivileged CTs and when the guest should only see a
specific share. For a trusted privileged CT that needs to mount NFS directly,
add these variables to its **PVE lifecycle** Vars and rerun `ct_create.yml`.

```yaml
ct_instance_allow_nfs_mount: true
ct_instance_restart_on_nfs_mount_change: false
```

Both options default to false. The normal creation task keeps `update: false`.
For a new CT, `ct_instance_features` already supports `mount: nfs` when the
API user may set it. The opt-in also handles existing CTs. It checks the local
node and VMID, reads the effective PVE config including pending changes,
and uses `pct set --features` with the config digest to append `nfs` while
preserving other feature flags and filesystems. It refuses unprivileged CTs
and explicit `lxc.apparmor.profile` overrides. A manual `unconfined` line
disables AppArmor confinement for the CT. Review and retire that workaround
during maintenance before opting in. The role never deletes a custom policy.

For a running CT, review `pct pending <VMID>` and schedule `pct reboot <VMID>`
on PVE. This applies **all** pending changes. Setting the restart option to
true lets the role reboot a running CT with an unapplied NFS permission.
The NFS option alone never starts a stopped CT. An independently enabled
NVIDIA restart can also apply the permission. Set
`ct_instance_restart_on_nvidia_passthrough_change: false` for a manual
maintenance window. Verify `pct config <VMID> --current 1` before running the
guest play. Setting the opt-in back to false stops management. To revoke
access, unmount first, remove just `nfs` from the PVE mount feature and
restart the CT.

The permission covers **any NFS export** available to the CT, including
writable exports. Restrict access on the server. NFS outages can block
host I/O. See [ADR-009](../../adr/adr-009-chonkcpp.md).
