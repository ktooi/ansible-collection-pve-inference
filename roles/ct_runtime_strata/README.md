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
  build tools and builds only the native `strata-nemochonk` target from
  [Strata v0.2.37](https://github.com/Niko1221/Strata/tree/7c98495a367b22cd968bb46f0a474058dbaf377b/engine/src/nemochonk).
  The [packaging script](https://github.com/Niko1221/Strata/blob/v0.2.37/tools/packaging/nemochonk/build.py#L185-L188)
  can distribute the pack-only `ncx` engine under the same executable name.
  Check for `--kv-init`, `--served-model-name` and safetensors in `--help`
  before using a prebuilt executable. Leave an existing Strata installation in place.
- Check `pvesm status` and `lvs -o lv_name,lv_size,data_percent,metadata_percent,lv_health_status`
  on the host. Mount a **separate filesystem** in the CT for models. Allow
  **at least 64 GiB free** for a new snapshot with the default reserve,
  plus headroom for filesystem overhead and other guests. A thin logical
  volume's advertised free space can exceed its pool's physical free space.
  The role checks the guest mount and available blocks. It cannot see the
  host pool. It never creates, resizes or mounts volumes.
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

Run on the controller from a collection checkout on the Ansible collections
path. The target must belong to `ct_targets`. Check mode validates settings only.

```bash
cp examples/strata/nemochonk-nano-512k.yml ~/nano.yml
# Edit ~/nano.yml before the first deployment.
ansible-playbook -i inventory/ playbooks/runtime_strata.yml --limit ct-strata -e @"$HOME/nano.yml" --check
ansible-playbook -i inventory/ playbooks/runtime_strata.yml --limit ct-strata -e @"$HOME/nano.yml"
```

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
| `mtp` | false | Use the embedded speculative head at depth 2 when enabled. |
| `readiness_retries`, `readiness_delay` | 120, 5 | Health retries and seconds between retries. |
| `test_generation` | false | Send one short completion after the API checks. Enabled in the example. |

## Acceptance

The service starts with `--elastic 1` and sets `--kv-init` equal to `--ctx`.
This uses more VRAM up front. [Strata issue 10711](https://github.com/Niko1221/Strata/issues/10711)
reports poor retrieval on fresh 522K requests with a small initial allocation
on a different GPU. Test retrieval across the entire prompt on your hardware.

On the CT, check the active context, GPU count and served ID.

```bash
curl -fsS http://127.0.0.1:8310/health
curl -fsS http://127.0.0.1:8310/v1/models
journalctl -u strata-nemochonk.service -b --no-pager -n 80
```

Expect `max_ctx` of 524288 and `gpus` of 2 for this profile. The health
response and short chat test do not measure accuracy or throughput at 512K.
Reapply unchanged to verify that no restart or download is needed.
