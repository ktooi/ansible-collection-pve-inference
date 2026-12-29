# ktooi.pve_inference

An Ansible Collection for building and operating **CT-based inference environments on Proxmox VE**.

This collection follows these principles:
- Keep **host-side** and **CT-side** responsibilities clearly separated.
- Keep runtime-specific logic isolated per role (`ct_runtime_*`).
- Prefer declarative lifecycle management for repeatability.

---

## Scope

### In scope
- Proxmox host GPU prerequisites.
- CT lifecycle management on PVE.
- Runtime foundation in CT (user, directories, optional runtime Python environment).
- Runtime deployment (initially vLLM).
- Checksum-pinned model/LoRA file deployment and backend-specific vLLM adapter configuration.
- Post-deployment validation checks.

### Out of scope (initial)
- Kubernetes cluster orchestration.
- VM-first architecture as the primary support path.
- Full multi-node distributed inference orchestration.
- Nested Docker/Podman as primary operational mode.

---

## Support policy (summary)
- **PVE 9.1.x**: supported (main)
- **PVE 8.x**: supported (compatibility path)
- **PVE 9.0.x / other 9.x minors**: best-effort
- Initial main path: **NVIDIA + vLLM**
- Designed to expand toward additional vendors/runtimes

See:
- [`docs/support-policy.md`](docs/support-policy.md)
- [`docs/gpu-matrix.md`](docs/gpu-matrix.md)
- [`docs/runtime-matrix.md`](docs/runtime-matrix.md)

---

## Collection and Role relationship

```mermaid
flowchart TD
    A[playbooks/host_nvidia_gpu.yml] --> B[role: host_gpu_common]
    A --> C[role: host_nvidia_gpu]

    D[playbooks/ct_create.yml] --> E[role: ct_instance]

    F[playbooks/runtime_vllm.yml] --> G[role: ct_runtime_common]
    F --> G2[role: ct_runtime_launcher_common]
    F --> H[role: ct_runtime_vllm]
    H --> H2[role: ct_model_artifacts]

    P[playbooks/runtime_muse_inference.yml] --> Q[role: ct_runtime_muse_inference]
    Q --> G
    Q --> H2[role: ct_model_artifacts]
    Q --> R[(Muse Inference systemd service)]

    MerlinPlay[playbooks/runtime_merlin.yml] --> Merlin[role: ct_runtime_merlin]
    Merlin --> G
    Merlin --> H2
    Merlin --> MerlinService[(Merlin systemd service)]

    S[playbooks/runtime_strata.yml] --> T[role: ct_runtime_strata]
    T --> G
    T --> H2
    T --> U[(Strata systemd service)]

    I[playbooks/validate.yml] --> J[role: ct_validate]

    LightPlay[playbooks/runtime_lightx2v.yml] --> Light[role: ct_runtime_lightx2v]
    Light --> G
    Light --> H2
    Light --> LightAPI[(RelayVSR task API)]

    C --> K[(PVE host GPU ready)]
    E --> L[(CT exists)]
    G --> M[(CT common runtime ready)]
    G2 --> M2[(shared launcher vars)]
    H --> N[(vLLM systemd service)]
    J --> O[(Validation result)]
    ChonkPlay[playbooks/runtime_chonkcpp.yml] --> Chonk[role: ct_runtime_chonkcpp]
    ModelStorage[playbooks/model_storage.yml] --> E
    E --> ModelNFS[role: model_nfs]
    Chonk --> ModelNFS
    Chonk --> G
    Chonk --> H2
    Chonk --> ChonkSvc[(chonk.cpp systemd service)]
```

---

## Installation

### Requirements
- Ansible Core `>=2.17` (required by `community.proxmox >=1.6.0`)
- `community.proxmox >=1.6.0`
- Controller Python packages: `proxmoxer >=2.0` and `requests` for CT lifecycle management.

Example `requirements.yml`:

```yaml
collections:
  - name: community.proxmox
    version: ">=1.6.0"
```

Install:

```bash
ansible-galaxy collection install -r requirements.yml
```

From the Collection checkout, install the Python dependencies in the same venv
used to run `ansible-playbook`:

```bash
python -m pip install -r requirements-controller.txt
python -c 'import sys, proxmoxer, requests; print(sys.executable); print("Proxmox dependencies OK")'
```

`ct_instance` delegates Proxmox API operations to `localhost`. These packages
must be importable by that task's Python interpreter on the Ansible controller;
installing them on PVE or inside a CT does not satisfy this requirement.
`ansible-galaxy` installs Collections, not their Python package dependencies.
If an import error reports a different interpreter, use that explicit Python
path with `-m pip` and the import check above.

---

## Usage

For model and adapter downloads declared in CT host variables, see
[LoRA deployment](docs/lora-deployment.md). The existing vLLM playbook handles
the files and runtime configuration together; no separate deployment script is needed.

### Supported CT distributions
- Debian: 12, 13
- Ubuntu (LTS): 22.04, 24.04
- RHEL and major RHEL clones: 9, 10 (Red Hat Enterprise Linux, AlmaLinux, Rocky Linux, Oracle Linux)

CT runtime roles load distribution-specific vars files via `tasks/variables.yml` + `vars/*.yml` to handle multi-distribution differences consistently.

Per-runtime restrictions still apply. The new native sd.cpp role initially has
a Debian/Ubuntu path and is **deployment-validation pending**; see
[its deployment guide](docs/sdcpp-deployment.md).

### Storage capacity

CT rootfs sizes are virtual allocations. Before CT creation or model downloads,
check physical capacity in the backing storage pool across all guests. A full
LVM thin pool can cause I/O errors and a read-only CT filesystem despite free
space reported by `df` inside the CT. See
[CT storage recovery](docs/troubleshooting-ct-storage.md).

If model initialization fails with Hub connection errors, use the service-context
checks and optional resolver setting in
[Hugging Face network troubleshooting](docs/troubleshooting-hf-network.md).


### 1) Prepare Proxmox API token (on PVE)

You need an API token with permissions to manage containers on the target node/storage.

Example (adapt for your policy):

```bash
# create automation user
pveum user add ansible@pve --password 'REPLACE_ME'

# create a role with required privileges (example)
pveum role add AnsiblePVE -privs "Sys.Modify VM.Allocate VM.Config.CPU VM.Config.Memory VM.Config.Disk VM.Config.Network VM.Config.Options VM.PowerMgmt Datastore.AllocateSpace Datastore.Audit SDN.Use"

# assign role to user (scope: /)
pveum aclmod / -user ansible@pve -role AnsiblePVE

# create token
pveum user token add ansible@pve ci-token --privsep 0
```

Store the token ID and secret securely (for example in `ansible-vault`).

Example vault workflow:

```bash
# create/edit encrypted vars file
ansible-vault create group_vars/pve_hosts/vault.yml

# or edit existing encrypted file
ansible-vault edit group_vars/pve_hosts/vault.yml

# run playbook with vault prompt
ansible-playbook -i inventory.ini playbooks/ct_create.yml --ask-vault-pass

# (alternative) use a vault password file
ansible-playbook -i inventory.ini playbooks/ct_create.yml --vault-password-file .vault_pass.txt
```

`group_vars/pve_hosts/vault.yml` example:

```yaml
vault_pve_api_token_secret: "REPLACE_WITH_REAL_TOKEN_SECRET"
vault_ct_root_password: "REPLACE_WITH_STRONG_PASSWORD"
vault_ct_root_pubkey: "ssh-ed25519 AAAA... your-key-comment"
# If you need to set HF_TOKEN, manage it securely via ansible-vault
vault_hf_token: "hf_xxx"
```

### Troubleshooting: 403 Forbidden (`Permission check failed (/, Sys.Modify)`)

If token authentication succeeds but CT creation fails with:

- `403 Forbidden: Permission check failed (/, Sys.Modify)`

the API user/token is authenticated, but required ACL privileges are missing.

Minimum fix:

- Include `Sys.Modify` in the role privileges used by Ansible.
- Re-apply ACL on `/` for the automation user (or a stricter path that still covers required operations).

Example:

```bash
pveum role modify AnsiblePVE -privs "Sys.Modify VM.Allocate VM.Config.CPU VM.Config.Memory VM.Config.Disk VM.Config.Network VM.Config.Options VM.PowerMgmt Datastore.AllocateSpace Datastore.Audit SDN.Use"
pveum aclmod / -user ansible@pve -role AnsiblePVE
```

Then verify with:

```bash
pveum user permissions ansible@pve
```

### Note: Is `ct_instance_unprivileged: false` required for vLLM?

No. In this collection, vLLM itself does **not** require a privileged CT.
What vLLM needs is GPU visibility inside CT (`/dev/nvidia*`, `libcuda.so.1`, and `torch.cuda` checks).

Operational guidance:

- Prefer `ct_instance_unprivileged: true` when using API tokens/non-root automation users.
- Use `ct_instance_unprivileged: false` only when you explicitly need privileged CT behavior and accept the security/permission trade-offs.

### Troubleshooting: 403 Forbidden (`Permission check failed (/vms/<vmid>, VM.Config.Options)`)

If you see:

- `403 Forbidden: Permission check failed (/vms/<vmid>, VM.Config.Options)`

then the API user/token can access the VM path but cannot modify CT options.
This role sets options such as `onboot`/`unprivileged`, so `VM.Config.Options` is required.

How to resolve:

- Ensure the role used by Ansible includes `VM.Config.Options`.
- Re-apply ACL for the automation user.

Example:

```bash
pveum role modify AnsiblePVE -privs "Sys.Modify VM.Allocate VM.Config.CPU VM.Config.Memory VM.Config.Disk VM.Config.Network VM.Config.Options VM.PowerMgmt Datastore.AllocateSpace Datastore.Audit SDN.Use"
pveum aclmod / -user ansible@pve -role AnsiblePVE
```

### Troubleshooting: 403 Forbidden (`Permission check failed (/sdn/... , SDN.Use)`)

If you see an error like:

- `403 Forbidden: Permission check failed (/sdn/zones/<zone>/<bridge>, SDN.Use)`

then your CT network bridge is managed by Proxmox SDN, and the API user/token lacks `SDN.Use`.

How to resolve:

- Ensure the role used by Ansible includes `SDN.Use`.
- Re-apply ACL to the automation user (for example on `/`), or grant ACL on the relevant SDN subtree according to your policy.

Example:

```bash
pveum role modify AnsiblePVE -privs "Sys.Modify VM.Allocate VM.Config.CPU VM.Config.Memory VM.Config.Disk VM.Config.Network VM.Config.Options VM.PowerMgmt Datastore.AllocateSpace Datastore.Audit SDN.Use"
pveum aclmod / -user ansible@pve -role AnsiblePVE
```

If you do not use SDN bridges, set `ct_instance_netif` to a non-SDN bridge or verify bridge naming/scope.

### Troubleshooting: 403 Forbidden (`changing feature flags for privileged container`)

If you see:

- `403 Forbidden: Permission check failed (changing feature flags for privileged container is only allowed for root@pam)`

this is a Proxmox restriction. For **privileged containers** (`ct_instance_unprivileged: false`), changing feature flags requires `root@pam`.

How to resolve:

- Preferred: set `ct_instance_unprivileged: true` for automation users/tokens.
- Or run with `ct_instance_api_user: root@pam` if your policy allows it.
- Or avoid feature changes on privileged CTs.

Note: this collection automatically omits the `features` parameter for privileged CTs unless `ct_instance_api_user` is `root@pam`.

### Troubleshooting: timeout while creating VM

The API module waits without streaming task progress. Before increasing the
default `ct_instance_timeout: 600`, inspect the actual creation task on PVE:

```bash
pvenode task list --vmid 102 --source all --limit 5
pvenode task status 'UPID:REPLACE_WITH_CREATION_TASK_ID'
pvenode task log 'UPID:REPLACE_WITH_CREATION_TASK_ID'
```

Replace the example VMID and UPID. A stopped task with `exitstatus=OK` or
`WARN*` has completed successfully; a running or failed task needs investigation.
Thin-pool warnings alone do not establish a failed creation.

This role uses `community.proxmox.proxmox` (`community.proxmox >=1.6.0`), which
accepts warning-completed tasks. Older implementations can keep waiting for
`WARNINGS: 1` until timeout. Timeout recovery now requires both the returned
UPID's successful result and a verified local CT before host-side configuration.
See [the CT role guidance](roles/ct_instance/README.md#creation-appears-to-wait-without-progress).

### Troubleshooting: 401 Unauthorized

If you see `401 Unauthorized: Authentication failed!`, check the following:

- `ct_instance_api_user` must be the token owner (example: `ansible@pve`).
- `ct_instance_api_token_id` should be the token name (example: `ci-token`).
  - This collection also accepts legacy `<user>!<token_name>` and normalizes it automatically.
- Ensure ACL is granted to the token owner on the target path (for example `/`).

Quick API test from bastion:

```bash
curl -sk -H "Authorization: PVEAPIToken=ansible@pve!ci-token=REPLACE_WITH_SECRET" \
  https://<PVE_HOST>:8006/api2/json/version
```

A successful response returns version JSON. If this fails with 401, the issue is credentials/ACL on Proxmox side.

### 2) Prepare inventory and vars

`inventory.ini`:

```ini
[pve_hosts]
pve01 ansible_host=192.0.2.10

[ct_targets]
ct-infer-01 ansible_host=198.51.100.20
```

`group_vars/pve_hosts.yml` (example):

```yaml
ct_instance_api_host: "192.0.2.10"
ct_instance_api_user: "ansible@pve"
ct_instance_api_token_id: "ci-token"
ct_instance_api_token_secret: "{{ vault_pve_api_token_secret }}"
ct_instance_validate_certs: false
ct_instance_password: "{{ vault_ct_root_password }}"
ct_instance_pubkey: "{{ vault_ct_root_pubkey }}"
ct_instance_node: "pve01"
ct_instance_vmid: 120
ct_instance_hostname: "ct-infer-01"
ct_instance_cores: 16            # CT CPU cores
ct_instance_memory: 131072       # CT memory (MiB)
ct_instance_rootfs_size: 512     # CT rootfs size (GiB)
ct_instance_storage: "local-lvm"
ct_instance_ostemplate: "local:vztmpl/debian-12-standard_12.0-1_amd64.tar.zst"
ct_instance_enable_nvidia_passthrough: true
```

`group_vars/ct_targets.yml` (example):

```yaml
# connection for post-create playbooks
ansible_user: "root"
# choose one auth method below
# ansible_password: "{{ vault_ct_root_password }}"
ansible_ssh_private_key_file: "~/.ssh/id_ed25519"

# shared launcher variables for runtimes with matching LLM semantics
ct_runtime_launcher_model: "meta-llama/Llama-3.1-8B-Instruct"
ct_runtime_launcher_context_length: 32768   # LLM context size
ct_runtime_launcher_tensor_parallel_size: 4
ct_runtime_launcher_pipeline_parallel_size: 1
ct_runtime_launcher_gpu_memory_utilization: 0.9
ct_runtime_launcher_max_num_seqs: 64
ct_runtime_launcher_max_num_batched_tokens: 8192
ct_runtime_launcher_port: 8000

# runtime-specific variables are still valid
ct_runtime_vllm_dtype: "auto"
ct_runtime_vllm_kv_cache_dtype: "auto"
# optional: authenticate Hugging Face Hub downloads for vLLM
ct_runtime_vllm_hf_token: "{{ vault_hf_token }}"
```

### Frequently tuned variables

These variables often vary by hardware size, model family, and throughput target:
- `ct_instance_cores`, `ct_instance_memory`, `ct_instance_rootfs_size`
- `ct_runtime_launcher_context_length`
- `ct_runtime_launcher_tensor_parallel_size`, `ct_runtime_launcher_pipeline_parallel_size`
- `ct_runtime_launcher_gpu_memory_utilization`
- `ct_runtime_launcher_max_num_seqs`, `ct_runtime_launcher_max_num_batched_tokens`
- `ct_runtime_vllm_dtype`, `ct_runtime_vllm_kv_cache_dtype`

### Preflight checks now included in roles

Roles read gathered values through `ansible_facts[...]`, including when
`INJECT_FACTS_AS_VARS` is disabled. This removes dependence on injected aliases
deprecated in ansible-core 2.21 and scheduled for removal in 2.24.

The collection now performs explicit precondition checks where assumptions were previously implicit, for example:
- `host_nvidia_gpu` checks Debian, the PVE kernel, exact headers for the running and selected kernels, and NVIDIA device nodes.
- Proxmox host side: apt install simulation guard to prevent plans that remove `proxmox-ve`
- Proxmox host side: DKMS autoinstall + kernel module variant detection (`nvidia-*` or `nvidia-current-*`) before module load
- CT side: distribution/version support assertions before runtime tasks via `tasks/variables.yml`
- CT vLLM side: default preflight checks for `libcuda.so.1`, `/dev/nvidia*`, and `torch.cuda` availability inside the venv

### GPU startup checks and worker recovery

All runtime playbooks support [shared service supervision](roles/ct_runtime_supervision/README.md).
For an NVIDIA guest, enable both checks in its inventory with

```yaml
ct_runtime_supervision:
  gpu_check_enabled: true
  watchdog_enabled: true
```

Merlin and Strata enable both by default. Muse enables the watchdog by default.
Other runtimes opt in. Check the role's endpoint and startup grace period
before enabling automatic recovery.

### 2.5) Ensure CT login works for subsequent playbooks

After `ct_create.yml`, runtime/validation playbooks connect to `ct_targets` via SSH.
Set at least one of the following in `group_vars/ct_targets.yml`:

- key auth: `ansible_user` + `ansible_ssh_private_key_file`
- password auth: `ansible_user` + `ansible_password`

If both `ct_instance_password` and `ct_instance_pubkey` are set, you can use either method.

If `pam_systemd.so` causes login delays on a Debian or Ubuntu CT, set
`ct_runtime_common_disable_pam_systemd: true` in its host variables or in
`inventory/group_vars/ct_targets.yml` for all affected CTs. The default is
`false`. All runtime playbooks share this setting. For an existing CT, use
[`playbooks/ct_pam_systemd.yml`](playbooks/ct_pam_systemd.yml) to apply it separately.
Review the [login effects and rollback steps](roles/ct_runtime_common/README.md#optional-pam_systemd-workaround) first.

### Troubleshooting: `CT <vmid> already exists on node`

For `state: present`, the role accepts an existing-CT error only after
`pct status <vmid>` verifies a local LXC CT on the SSH target.
VMIDs are shared by QEMU VMs and CTs across the cluster, so an API message that
`VM <vmid> already exists` may refer to a different resource.

If you still see this error, verify that:

- `ct_instance_vmid` points to the intended existing CT.
- For a new CT, its VMID is unused across all VMs and CTs; inspect allocations
  with `pvesh get /cluster/resources --type vm` on PVE. Obtain an unused candidate
  with `pvesh get /cluster/nextid` (this does not reserve the ID).
- The API destination, `ct_instance_node`, and inventory SSH destination refer
  to the same PVE node and cluster when configuring host-side passthrough.
- the role/task version in your execution environment is the latest one.

### Troubleshooting: /dev/nvidia* missing in CT

If `runtime_vllm` fails with `/dev/nvidia* missing`, configure CT device passthrough.

Recommended with this collection:

```yaml
ct_instance_enable_nvidia_passthrough: true
```

Then re-run `playbooks/ct_create.yml` so the role writes passthrough entries to `/etc/pve/lxc/<vmid>.conf`.
Automatic passthrough discovers actual device numbers and includes `libcuda.so.1` / `libnvidia-ml.so.1` binds by default. Set `ct_instance_nvidia_gpus: all` to expose every available GPU, or use a list such as `[0, 2]`. The default `null` keeps available legacy GPU 0/1 nodes.
If the passthrough block changes, the role can restart CT automatically (`ct_instance_restart_on_nvidia_passthrough_change: true`).

### Troubleshooting: torch reports `CUDA unknown error` in CT

If torch probe shows `device_count > 0` but `is_available=False` with `CUDA unknown error`,
check `/dev/nvidia-uvm` inside CT. If it is not a character device (for example `----------` regular file),
host-side UVM device creation/passthrough is incomplete.

Recommended recovery:

1. Re-run host GPU preparation role (ensures NVIDIA modules/device nodes on host).
2. Re-run `playbooks/ct_create.yml` to re-apply passthrough block and CT restart.
3. Re-run runtime playbook.

### Troubleshooting: apt 404 in runtime playbooks

If `runtime_*` playbooks fail in `ct_runtime_common` with Debian `404 Not Found` during package install, the CT apt cache is stale.
This collection refreshes apt cache before install and retries once.

Optional tuning:

```yaml
ct_runtime_common_apt_cache_valid_time: 0
```

Set in `group_vars/ct_targets.yml` to force apt cache refresh every run.

### 3) Execute playbooks

```bash
ansible-playbook -i inventory.ini playbooks/host_nvidia_gpu.yml
ansible-playbook -i inventory.ini playbooks/ct_create.yml
ansible-playbook -i inventory.ini playbooks/runtime_vllm.yml
ansible-playbook -i inventory.ini playbooks/validate.yml
```

---

## Required variables quick reference (collection-level)

> This table contains variables that are typically **required** for practical execution.
> For complete variable lists, see each role README.

| Variable | Description | Default | Allowed values |
|---|---|---|---|
| `ct_instance_api_host` | Proxmox API endpoint host/IP | `{{ inventory_hostname }}` | Valid hostname/IP |
| `ct_instance_api_user` | Proxmox API user | `root@pam` | Valid PVE API user (e.g. `ansible@pve`) |
| `ct_instance_api_token_id` | API token name (preferred) or legacy `<user>!<token_name>` | `""` | `ci-token` (preferred), or `<user>!<token_name>` |
| `ct_instance_api_token_secret` | API token secret | `""` | Token secret string |
| `ct_instance_validate_certs` | Validate HTTPS cert for Proxmox API | `false` | `true` / `false` |
| `ct_instance_password` | Initial CT root password (optional) | `""` | Non-empty string (prefer vault) |
| `ct_instance_pubkey` | Initial CT root public key (optional) | `""` | SSH public key line |
| `ct_instance_node` | Target PVE node | `pve` | Existing node name |
| `ct_instance_vmid` | CT VMID | `100` | Positive integer, unique on cluster |
| `ct_instance_cores` | CT CPU core count | `8` | Integer `>=1` |
| `ct_instance_memory` | CT memory size (MiB) | `32768` | Integer `>=512` |
| `ct_instance_rootfs_size` | CT rootfs size (GiB) | `128` | Integer `>=8` |
| `ct_instance_storage` | Storage for rootfs | `local-lvm` | Existing PVE storage ID |
| `ct_instance_timeout` | Proxmox task wait timeout (seconds) | `600` | Integer `>=30` |
| `ct_instance_enable_nvidia_passthrough` | Manage NVIDIA passthrough block in CT config | `false` | `true` / `false` |
| `ct_instance_nvidia_gpus` | Select host GPU device nodes; selections may overlap between CTs | `null` | `all`, non-empty integer list, or `null` |
| `ct_instance_nvidia_bind_nvidia_smi` | Read-only bind of the host `nvidia-smi` into the CT | `false` | `true` / `false` |
| `ct_instance_ostemplate` | CT OS template | Debian 12 template path | Existing `vztmpl` path |
| `ct_runtime_vllm_model` | Model ID served by vLLM | `mistralai/Mistral-7B-Instruct-v0.3` | Valid Hugging Face/local model identifier |
| `ct_runtime_vllm_hf_token` | Optional Hugging Face token used by vLLM downloads (`HF_TOKEN`) | `""` | Empty or token string (prefer vault) |
| `ct_runtime_vllm_tensor_parallel_size` | Tensor parallel size | `1` | Integer `>=1` |
| `ct_runtime_vllm_max_model_len` | LLM context size | `8192` | Integer `>=1` |

Detailed role docs:
- [`roles/host_gpu_common/README.md`](roles/host_gpu_common/README.md)
- [`roles/host_nvidia_gpu/README.md`](roles/host_nvidia_gpu/README.md)
- [`roles/host_amd_gpu/README.md`](roles/host_amd_gpu/README.md)
- [`roles/ct_instance/README.md`](roles/ct_instance/README.md)
- [`roles/ct_runtime_supervision/README.md`](roles/ct_runtime_supervision/README.md)
- [`roles/ct_runtime_common/README.md`](roles/ct_runtime_common/README.md)
- [`roles/ct_runtime_launcher_common/README.md`](roles/ct_runtime_launcher_common/README.md)
- [`roles/ct_runtime_vllm/README.md`](roles/ct_runtime_vllm/README.md)
- [`roles/ct_runtime_muse_inference/README.md`](roles/ct_runtime_muse_inference/README.md)
- [`roles/ct_runtime_merlin/README.md`](roles/ct_runtime_merlin/README.md)
- [`roles/ct_runtime_strata/README.md`](roles/ct_runtime_strata/README.md)
- [`roles/ct_runtime_sdcpp/README.md`](roles/ct_runtime_sdcpp/README.md)
- [`roles/ct_runtime_sglang/README.md`](roles/ct_runtime_sglang/README.md)
- [`roles/ct_runtime_lightx2v/README.md`](roles/ct_runtime_lightx2v/README.md)
- [`roles/ct_runtime_tgi/README.md`](roles/ct_runtime_tgi/README.md)
- [`roles/ct_runtime_ollama/README.md`](roles/ct_runtime_ollama/README.md)
- [`roles/ct_runtime_chonkcpp/README.md`](roles/ct_runtime_chonkcpp/README.md)
- [`roles/model_nfs/README.md`](roles/model_nfs/README.md)
- [`roles/ct_validate/README.md`](roles/ct_validate/README.md)

---

## Playbooks

- `playbooks/host_nvidia_gpu.yml`
- `playbooks/host_nvidia_kernel.yml` — Prepare NVIDIA headers and modules on an existing host before a kernel reboot. Use `--check` for a read-only check. See the [kernel update guide](roles/host_nvidia_gpu/README.md#preparing-a-kernel-update).
- `playbooks/host_amd_gpu.yml`
- `playbooks/ct_create.yml`
- `playbooks/runtime_vllm.yml`
- `playbooks/runtime_muse_inference.yml`
- `playbooks/runtime_merlin.yml`
- `playbooks/runtime_strata.yml`
- `playbooks/runtime_sdcpp.yml`
- `playbooks/runtime_sglang.yml`
- `playbooks/runtime_lightx2v.yml`
- `playbooks/runtime_tgi.yml`
- `playbooks/runtime_ollama.yml`
- `playbooks/runtime_chonkcpp.yml`
- `playbooks/model_storage.yml`
- `playbooks/chonkcpp_storage.yml`
- `playbooks/validate.yml`

---

## License

MIT

## vLLM: STT, speaker diarization, and image/video generation

`ct_runtime_vllm` supports transcription and speaker-labeled transcription with supported
models through core vLLM, and image/video generation through vLLM-Omni. See the
[role README](roles/ct_runtime_vllm/README.md#deploying-audio-image-and-video-models)
for upgrade settings, model-specific variables, and API examples.
Image/video generation requires Omni and a compatible GPU, Python, and CUDA environment.

For separate STT and image CTs sharing the same host GPUs, see
[the shared-GPU deployment example](examples/shared-nvidia/README.md).

## Merlin Engine

The [Merlin role](roles/ct_runtime_merlin/README.md) serves Mistral's official
NemoChonk Nano MXFP4 snapshot across four RTX 3090 cards.
The [512K example](examples/merlin/nemochonk-nano-512k.yml) uses a read-only
model export, one server with four concurrent sequences, P2P off and loopback
access. Check GPU capacity under load and restrict remote access with a proxy.

## Strata

The [Strata role](roles/ct_runtime_strata/README.md) serves text chat in a CUDA-ready CT.
Choose a 512K example and point it at a dedicated local or NFS mount.

Strata checks GPU access at every start, saves engine logs and monitors
the loaded model. See [recovery settings](roles/ct_runtime_strata/README.md#startup-and-recovery)
and [optional API authentication](roles/ct_runtime_strata/README.md#optional-api-key).

- [NemoChonk Nano](examples/strata/nemochonk-nano-512k.yml) uses Mistral MXFP4 safetensors on one or two GPUs. This is the default.
- [Qwen4 35B-A3B](examples/strata/qwen4-35b-512k.yml) uses Unsloth UD-Q4_K_XL GGUF on one to four GPUs.
- [Custom Qwen4](examples/strata/qwen4-custom.yml) selects compatible 35B-A3B GGUF files in inventory. Budget for the selected files plus the download reserve.

Allow at least 64 GiB for a new Nano download or 39 GiB for the pinned Qwen4 on the mount
and backing storage. GPU deployment validation is pending.

## Muse Inference

Use [the Muse role](roles/ct_runtime_muse_inference/README.md) to serve Meta
Glimmer 1.5 or 1.0 in an existing NVIDIA CT. The role supports catalog pulls
and local CUDA exports, checks the worker and model ID, and optionally tests
chat generation. It uses its own venv and systemd unit. The default listener
is 127.0.0.1 on port 8000. See the [vision example](examples/muse-inference/glimmer-vision.yml)
for a separate port and a GPU selection. Live deployment validation is pending.
By default a [systemd timer](roles/ct_runtime_muse_inference/README.md#automatic-worker-recovery)
restarts a running service after three consecutive worker health check failures.
It respects manual stops.

If CT DNS blocks the initial pull, you can [stage the verified Glimmer 1.5 INT4
vision export over SSH](roles/ct_runtime_muse_inference/README.md#stage-glimmer-15-int4-vision-from-a-connected-machine).
For an existing Git LFS clone, see [local HTTP mirrors and mounted exports](examples/muse-inference/README.md).

## LightX2V RelayVSR

The [LightX2V role](roles/ct_runtime_lightx2v/README.md) runs an asynchronous
super-resolution API for CT-local videos. Select [native 2×](examples/lightx2v/relayvsr-x2.yml)
or [original 4×](examples/lightx2v/relayvsr-x4.yml) with a single GPU or
two-GPU sequence parallelism. The unauthenticated API defaults to loopback.
GPU acceptance is pending.

## stable-diffusion.cpp: native image API backend

`ct_runtime_sdcpp` builds a commit-pinned native `sd-server` and manages a separate
systemd service in an existing GPU CT. It reuses account/directory and model-file
preparation without a runtime Python venv or LLM launcher settings. It does not
change the PVE host driver, create CTs or stop existing vLLM services.

See the [deployment and acceptance guide](docs/sdcpp-deployment.md),
[P-H3 W4A8/INT8 example](examples/sdcpp/README.md) and
[role variables](roles/ct_runtime_sdcpp/README.md).
The example pins model revisions and SHA256 values and requests four-GPU layer
placement. It does not promise equal VRAM use or capacity reserved for an LLM.

Build parallelism defaults to `2`. Set `ct_runtime_sdcpp_build_jobs: auto` to use
the build user's available CPU count inside the CT, or a positive integer to cap
memory/CPU use. The role logs the selected count and retains the build cache when
only this limit changes; see [build parallelism](roles/ct_runtime_sdcpp/README.md#build-parallelism).

Service `PrivateTmp` isolation is opt-in (`ct_runtime_sdcpp_private_tmp: false` by
default), because some LXC guests reject mount namespaces with `226/NAMESPACE`
before execution. See [recovery steps](docs/sdcpp-deployment.md#recover-from-226namespace).

**Implementation direction approved; final design acceptance is pending actual
deployment tests.** [ADR-006](adr/adr-006-sdcpp-runtime.md) remains Proposed until
CUDA build, model generation/editing, per-GPU memory, LLM co-residency and
lifecycle results are recorded. This status is distinct from local code checks.

## Shared NFS model storage

Use [one optional `ct_model_nfs` mapping](examples/model-nfs/README.md) for a
PVE bind or a direct guest mount. Select each model using the runtime's
existing path variables. Leave the mapping undefined for local deployments.

## chonk.cpp

Use [the chonk.cpp role](roles/ct_runtime_chonkcpp/README.md) to serve NemoChonk
Nano GGUF with one NVIDIA GPU per process and host RAM. The [512K trial](examples/chonkcpp/nemochonk-nano-512k.yml)
uses V3sr's community Q8_0-MXFP4 conversion. Check the dedicated model mount
and physical PVE pool space first. GPU acceptance is pending.

The [multi-GPU example](examples/chonkcpp/instances.yml) configures two
replicas and a separate Qwen4 model in one CT. Each worker has its own
systemd unit and optional supervision. The [optional router](roles/ct_runtime_load_balancer/README.md)
selects a model by ID and can keep a session on one healthy replica.

Use the [NFS settings](examples/chonkcpp/nfs.yml) for a pre-staged share.
Mount it on PVE and bind it into the CT or mount it directly in a capable CT.
GGUF downloads and SHA-256 checks are independently configurable.
See [storage setup](examples/chonkcpp/README.md).
