# Shared NFS model storage

Copy [share.yml](share.yml) and set the exact export and guest mount point.
The same `ct_model_nfs` mapping works across runtimes. Leave it undefined for
a local deployment. Each runtime still selects its own model and controls
downloads. Keep credentials, source, virtual environments and logs local.

## Option 1 — PVE bind

Prefer this option for unprivileged CTs. On the controller, put the following
in a separate `bind.yml` with a real CT ID, a free slot and a dedicated
mount point on the owner node.

```yaml
ct_instance_model_vmid: 9001
ct_instance_model_slot: mp1
ct_instance_model_host_path: /mnt/bindmounts/models
```

```bash
ansible-playbook -i inventory/ playbooks/model_storage.yml --limit pve-owner -e @share.yml -e @bind.yml --check
ansible-playbook -i inventory/ playbooks/model_storage.yml --limit pve-owner -e @share.yml -e @bind.yml
```

Plan a shutdown before adding a new slot. The play never stops or starts
the CT. The [host guard](../../roles/ct_instance/README.md#nfs-bind-for-an-existing-ct)
requires the share before starting the CT. Start the CT before running its
runtime play. An existing bind or externally mounted export with matching
source, path, protocol and mode only needs the runtime play.

## Option 2 — Direct guest mount

Set `ct_model_nfs.mount_in_ct: true` in the mapping and skip the PVE storage
play. Use a Debian-family guest with permission to mount NFS. See the
[privileged CT preparation](../../roles/ct_instance/README.md#direct-nfs-mounts-in-a-privileged-ct)
for AppArmor restrictions. The runtime does not change CT privileges.
The [NFS client](../../roles/model_nfs/README.md) installs nfs-common, persists
the mount in fstab and checks the live export. The controller needs ansible.posix.

## Select a model

For example, put this in `runtime.yml` for a pre-staged vLLM model.

```yaml
ct_runtime_vllm_model: "{{ ct_model_nfs.path }}/huggingface.co/publisher/model"
ct_model_artifacts: []
```

```bash
ansible-playbook -i inventory/ playbooks/runtime_vllm.yml --limit inference-ct -e @share.yml -e @runtime.yml
```

Use an existing path readable by the runtime account. Configure one runtime
at a time. Mounting the share alone does not move models, redirect Hub caches
or disable downloads. A Hub ID can still trigger a local download.

| Runtime | Settings for pre-staged files |
|---|---|
| vLLM | `ct_runtime_vllm_model` points to the model directory. Leave `ct_model_artifacts` empty. |
| SGLang | Set `ct_runtime_sglang_model` to the directory. |
| TGI | Set `ct_runtime_tgi_model` to the directory. |
| Muse | Set `ct_runtime_muse_inference_local_model` to the .pte file, clear `ct_runtime_muse_inference_variant` and leave `ct_runtime_muse_inference_artifacts` empty. |
| sd.cpp | Map `ct_runtime_sdcpp_components` to absolute file paths and leave `ct_runtime_sdcpp_artifacts` empty. |
| Ollama | Set `ct_runtime_ollama_serve_models_path` to a precreated Ollama store below the mount. Disable `ct_runtime_ollama_pull_model` on a read-only share. |
| Merlin | Set `ct_runtime_merlin_model_dir` to the [official NemoChonk snapshot](../merlin/nemochonk-nano-512k.yml) under the mount. Use read-only NFS and keep downloads disabled. |
| Strata | Set `ct_runtime_strata_model_dir` below the mount and set `ct_runtime_strata_download_models: false` for a staged [Nano or Qwen4 snapshot](../../roles/ct_runtime_strata/README.md). |
| chonk.cpp | Set `ct_runtime_chonkcpp_model_dir` below the mount, select the GGUF and set `ct_runtime_chonkcpp_download_models: false`. Existing chonk.cpp NFS keys remain supported. |

## Operations

- The service checks the NFS source, filesystem and access mode at startup.
  Deployment also verifies the selected protocol. Check mode cannot confirm
  service access or guarantee that the share will be available at startup.
- Grant the service account read and traversal permissions on the NAS.
  Account for CT UID/GID mapping. With root squashing, root may lack access
  and ownership changes can fail. Prefer pre-staged read-only files.
  Use separate writable namespaces for caches and serialize writers.
- Hard NFS mounts can block I/O during an outage. A PVE startup guard can
  delay the whole CT. A shared filesystem is outside normal CT backups.
- To retire the mount, stop dependent services, switch model paths and
  remove the mapping from their configuration. Reapply the runtime roles
  with local settings. Removing the mapping does not unmount storage,
  modify fstab, detach an mp slot or remove a PVE startup guard. Retire
  [host bindings](../chonkcpp/README.md) separately during maintenance.
