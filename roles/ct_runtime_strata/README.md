# ct_runtime_strata

Serve the [official Mistral NemoChonk Nano 95B A7B Preview](https://huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview/tree/001e8a39c5a0559a4da5683056bcc5547f0a2a18)
through the native Strata OpenAI HTTP server in a CUDA-ready CT. This first
profile targets text chat with the original MXFP4 experts. GPU deployment
and long-context acceptance are pending.

## Before deploying

- Use Debian 12/13 or Ubuntu 24.04 on x86-64 with systemd. Provision GPU devices
  and driver libraries first. The service account must be able to see the
  selected CUDA ordinals. Allow host RAM for CPU experts as well as VRAM.
- For a source build, provide a compatible CUDA development toolkit with
  nvcc and cuBLAS, plus outbound GitHub and apt access. The role installs
  CMake (3.24 or later required), Ninja and a C++ compiler. It builds the native `strata-nemochonk` target from
  [Strata v0.2.41](https://github.com/Niko1221/Strata/tree/b931c30634583e5db46bb8ef95433b13d588c249/engine/src/nemochonk)
  and checks for engine version `0.1.93` before any model transfer.
  The [packaging script](https://github.com/Niko1221/Strata/blob/v0.2.41/tools/packaging/nemochonk/build.py#L185-L188)
  can distribute the pack-only `ncx` engine under the same executable name.
  Check for `--kv-init`, `--served-model-name` and safetensors in `--help`
  before using a prebuilt executable. The role leaves a supplied binary in place.
- Check `pvesm status` and `lvs -o lv_name,lv_size,data_percent,metadata_percent,lv_health_status`
  on the host. Mount a **separate filesystem** in the CT for models. Allow
  **at least 64 GiB free** for a new snapshot with the default reserve,
  plus headroom for filesystem overhead and other guests. A thin logical
  volume's advertised free space can exceed its pool's physical free space.
  The role checks the guest mount and available blocks. It cannot see the
  host pool. It never creates or resizes volumes. For NFS use the
  [shared mount settings](../../examples/model-nfs/README.md) below.
- Use a dedicated directory on that mount. Keep symlinks, extra weight
  shards and GGUF files out of the directory. Allow space on the CT root
  disk for packages, source and build files.

## Mirror and deploy

On the mirror host, set `webroot` to the directory served by HTTP. The
following example downloads 63,329,284,335 bytes. Serve the actual files,
including the four sharded safetensors. Check the model license before use.

```bash
webroot=/srv/www
repo=mistralai/NemoChonk-Nano-95B-A7B-Preview
hf download "$repo" --revision 001e8a39c5a0559a4da5683056bcc5547f0a2a18 \
  --include 'consolidated-*.safetensors' consolidated.safetensors.index.json params.json tekken.json \
  --local-dir "$webroot/huggingface.co/$repo"
```

In the [512K example](../../examples/strata/nemochonk-nano-512k.yml), replace
the mirror host and choose the CT mount and GPU IDs. The role verifies every
file against the [pinned manifest](vars/main.yml) and downloads only missing
or damaged files with `ct_model_artifacts`. The mirror uses direct HTTP(S)
without proxy discovery. The staging directory and files are root-owned.
Alternatively, mount the verified mirror directory tree read-only, set
`ct_runtime_strata_mirror_url: ""` and point `ct_runtime_strata_model_dir`
at the snapshot below the mount. In either mode the role reads every existing
weight to verify SHA-256 on each run.

### Read directly from NFS

Use the [common NFS example](../../examples/model-nfs/README.md). Prepare
the PVE bind with `playbooks/model_storage.yml` for an unprivileged guest,
or choose a direct mount on an authorized guest. Pass the same
`ct_model_nfs` mapping to `playbooks/runtime_strata.yml` along with these
variables for an existing snapshot.

```yaml
ct_runtime_strata_mirror_url: ""
ct_runtime_strata_model_dir: "{{ ct_model_nfs.path }}/huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview"
```

The guest verifies the export before deployment. On NFS the Strata account
reads the files for validation so a root-squashed client can use pre-staged
weights. Ensure that account has read and traversal access. Allow for a full
snapshot read on each deployment. Startup checks the export and mode again.
Mirror repairs need a writable share that permits root-owned transfers.

Run on the controller from a collection checkout on the Ansible collections
path. The target must belong to `ct_targets`. Check mode validates settings only.

```bash
cp examples/strata/nemochonk-nano-512k.yml ~/nano.yml
# Edit ~/nano.yml before the first deployment.
ansible-playbook -i inventory/ playbooks/runtime_strata.yml --limit ct-strata -e @"$HOME/nano.yml" --check
ansible-playbook -i inventory/ playbooks/runtime_strata.yml --limit ct-strata -e @"$HOME/nano.yml"
```

## Upgrading an existing deployment

Reapply the playbook during a maintenance window. When `ct_runtime_strata_binary`
is empty, the role keeps each release in its own source and build directories.
It checks the release commit and working tree before compiling. A new executable
path triggers a service restart. The old build and checkout remain on disk.
The model revision is unchanged, so verified shards are reused.

With `ct_runtime_strata_binary` set, select the new native executable yourself.
Use a new path for the update so the unit changes and systemd restarts the
service. The role checks CLI capabilities and leaves version selection to you.

## Variables

All keys below have the prefix `ct_runtime_strata_`. See [defaults](defaults/main.yml).

| Suffix | Default | Purpose |
|---|---|---|
| `binary` | empty | Existing native executable path. Empty builds the pinned source as the service user. |
| `cuda_home`, `cuda_arch`, `build_jobs` | `/usr/local/cuda`, `"86"`, 2 | Build toolkit, CMake SM target for RTX 3090, parallel jobs. |
| `ld_library_path` | CUDA and NVIDIA library paths | Used for CUDA probes, build, CLI and service. |
| `user`, `group`, `home` | `strata`, `strata`, `/var/lib/strata` | Dedicated runtime account and build workspace. |
| `supplementary_groups` | `[]` | Append existing guest groups for GPU access. |
| `service_name` | `strata-nemochonk.service` | Dedicated systemd unit. |
| `model_mount`, `model_dir` | `/mnt/models`, its `NemoChonk-Nano-95B-A7B-Preview` subdirectory | Mount and absolute local model directory. |
| `mirror_url`, `download_timeout` | empty, 600 | Optional HTTP(S) directory without credentials or query string, socket timeout in seconds. |
| `storage_reserve_gib` | 5 | Extra free space required when downloading. |
| `served_model_name` | `nemochonk-nano` | Model ID for OpenAI clients. |
| `bind_host`, `port` | `127.0.0.1`, 8310 | IPv4 listener. This server has no authentication. Prefer an SSH tunnel or an authenticated reverse proxy for remote clients. |
| `gpu_ids` | `[0, 1]` | One CUDA ordinal or two distinct ordinals for pipeline splitting. |
| `vram_reserve_gib` | 1.5 | Per-GPU headroom for expert cache sizing. This does not cap total GPU memory. |
| `context`, `kv` | 524288, `q8_0` | Combined input/output limit and KV format (`bf16`, `q8_0`, `q4_0`). |
| `kv_init` | `context` | Initial KV allocation in tokens, from 256 through `context`. |
| `mtp` | false | Use the embedded speculative head at depth 2 when enabled. |
| `readiness_retries`, `readiness_delay` | 120, 5 | Health retries and seconds between retries. |
| `test_generation` | false | Send one short completion after the API checks. Enabled in the example. |

## Acceptance

By default the service maps the full context at startup. Strata
[fixed a VRAM reserve issue in v0.2.39](https://github.com/Niko1221/Strata/issues/10711#issuecomment-7974422537)
that affected fresh 522K requests during elastic growth. To start with a smaller
KV cache on v0.2.41, set `ct_runtime_strata_kv_init: 4096`. The service keeps
`--elastic 1` and the same `--ctx` limit. The engine can use the available
VRAM for experts. Test retrieval on a fresh long request before relying on it.

On the CT, check the active context, GPU count and served ID.

```bash
curl -fsS http://127.0.0.1:8310/health
curl -fsS http://127.0.0.1:8310/v1/models
journalctl -u strata-nemochonk.service -b --no-pager -n 80
```

Expect `max_ctx` of 524288 and `gpus` of 2 for this profile. The health
response and short chat test do not measure accuracy or throughput at 512K.
Reapply unchanged to verify that no restart or download is needed.
