# ct_runtime_strata

Serve text chat through an OpenAI-compatible endpoint in an NVIDIA CT.
Select one of these profiles with `ct_runtime_strata_model_family`. Each
family selects an engine, default file manifest and API checks.

| Family | Weights | CUDA devices | Default service and endpoint |
|---|---|---|---|
| `nemochonk` (default) | [Mistral Nano 95B A7B Preview](https://huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview/tree/001e8a39c5a0559a4da5683056bcc5547f0a2a18) MXFP4 safetensors | 1–2 | `strata-nemochonk.service`, `http://127.0.0.1:8310/v1` |
| `qwen4` | [Unsloth Qwen4 35B-A3B](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/252c8a4e6592fd0e6e9a603f0230eb55eddcbe5c/UD-Q4_K_XL) UD-Q4_K_XL GGUF or [compatible variants](#select-a-qwen4-fine-tune-or-another-quantization) | 1–4 | `strata-qwen4.service`, `http://127.0.0.1:8311/v1` |

GPU deployment and long-context acceptance are pending. Switching families
leaves the old unit running. Stop competing services first when sharing GPUs.

## Before deploying

- Use Debian 12/13 or Ubuntu 24.04 on x86-64 with systemd. Provision GPU devices
  and driver libraries first. The service account must be able to see the
  selected CUDA ordinals. Allow host RAM for CPU experts as well as VRAM.
- For a source build, provide a compatible CUDA development toolkit with
  nvcc and cuBLAS, plus outbound GitHub and apt access. The role installs
  CMake (3.24 or later required), Ninja and a C++ compiler. It builds the selected target from
  [Strata v0.2.46](https://github.com/Niko1221/Strata/tree/d339af10f7739b49ffcf49349250d7aef39a45a3/engine)
  and checks for engine version `0.1.98` before any model transfer.
  For Nano use only the native `strata-nemochonk` CMake target.
  The [packaging script](https://github.com/Niko1221/Strata/blob/v0.2.46/tools/packaging/nemochonk/build.py#L185-L188)
  can distribute the pack-only `ncx` engine under the same executable name.
  Check for `--kv-init`, `--served-model-name` and safetensors in `--help`
  before using a prebuilt executable. The role leaves a supplied binary in place.
- Check `pvesm status` and `lvs -o lv_name,lv_size,data_percent,metadata_percent,lv_health_status`
  on the host. Mount a **separate filesystem** in the CT for models. Allow
  at least **64 GiB for Nano** or **39 GiB for the pinned Qwen4** for a new download with the default reserve,
  plus headroom for filesystem overhead and other guests. A thin logical
  volume's advertised free space can exceed its pool's physical free space.
  The role checks the guest mount and available blocks. It cannot see the
  host pool. It never creates or resizes volumes. For NFS use the
  [shared mount settings](../../examples/model-nfs/README.md) below.
- Use regular files in a directory without symlinks on that mount. For
  pinned profiles, keep extra weights out of the directory. Allow space on the CT root
  disk for packages, source and build files.

## Qwen4 from a shared model repository

On the mirror host, set `webroot` to the exported repository root. This
downloads the two GGUF shards (36,239,364,384 bytes). The role uses the
[upstream file sizes and SHA-256 pins](https://github.com/Niko1221/Strata/blob/v0.2.46/terminal/strata_control/qwen4_family.py).
This is a third-party quantization. A matching hash identifies the release
bytes and does not assess the model's behavior. NVIDIA and RadixArk NVFP4
safetensors and `.strata` packs are unsupported here.

```bash
webroot=/srv/models
repo=unsloth/Qwen4-35B-A3B-GGUF
hf download "$repo" --revision 252c8a4e6592fd0e6e9a603f0230eb55eddcbe5c \
  --include 'UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-*-of-00002.gguf' \
  --local-dir "$webroot/huggingface.co/$repo"
```

On the controller, copy the [Qwen4 example](../../examples/strata/qwen4-35b-512k.yml).
It uses a pre-staged mount, four SM86 devices, one conversation and a
524288-token context. Set `ct_model_nfs` for [NFS](#read-directly-from-nfs)
or use an existing separate filesystem at `ct_runtime_strata_model_mount`.
For HTTP staging point `ct_runtime_strata_mirror_url` at the `UD-Q4_K_XL`
directory and enable `ct_runtime_strata_download_models`.

```bash
cp examples/strata/qwen4-35b-512k.yml ~/qwen4.yml
# Set the CT mount, GPU IDs and listener in ~/qwen4.yml.
ansible-playbook -i inventory/ playbooks/runtime_strata.yml --limit ct-strata -e @"$HOME/qwen4.yml" --check
ansible-playbook -i inventory/ playbooks/runtime_strata.yml --limit ct-strata -e @"$HOME/qwen4.yml"
```

The role compiles `strata` with CUDA and `STRATA_GEOMETRY=q4_lite`. A supplied
engine must report the pinned version and geometry. Both modes require GitHub
access for the initial source checkout and a Python package index for the
release's pinned `terminal/requirements.txt` in a dedicated venv. The
[upstream direct preparation tool](https://github.com/Niko1221/Strata/blob/v0.2.46/terminal/tools/qwen4_direct.py)
creates tokenizer data and maps in the service home. The weights remain on
the mount. Keep them available and immutable during inference. Changes to file paths, sizes,
timestamps or inode numbers select a new local cache. Older cache directories are retained.
A slow NAS can affect cold starts and inference when weights leave memory.

The systemd unit runs `terminal/serve/server.py --engine strata --offline`
with automatic layer splitting. Qwen4 uses GPU IDs in PCI bus order. Older
KV pages can spill to host RAM. The default resident window at 512K is
32768 tokens. Check available RAM and VRAM before sending long requests.
On the CT, verify `loaded: true`, `family: qwen4` and `max_context: 524288`.

```bash
curl -fsS http://127.0.0.1:8311/health
curl -fsS http://127.0.0.1:8311/v1/models
journalctl -u strata-qwen4.service -b --no-pager -n 80
```

## Select a Qwen4 fine-tune or another quantization

Copy [the custom example](../../examples/strata/qwen4-custom.yml) into the
target's `host_vars`. Set the directory, filenames, GPUs and OpenAI model ID.
Use a separate directory or unique filenames for each release so a running
server can keep reading its original weights. Avoid passing the pinned
example with `-e` because extra vars override inventory.

```yaml
ct_runtime_strata_model_family: qwen4
ct_runtime_strata_model_profile: custom
ct_runtime_strata_model_dir: "{{ ct_runtime_strata_model_mount }}/qwen4-custom"
ct_runtime_strata_model_files:
  - name: custom.gguf
ct_runtime_strata_download_models: false
ct_runtime_strata_verify_model_hash: false
ct_runtime_strata_served_model_name: qwen4-custom
```

This example assumes an independently verified, immutable snapshot. For a
numbered split, replace the single item with every shard in order, starting at
`custom-00001-of-00002.gguf` followed by `custom-00002-of-00002.gguf` for a
two-file split. Strata discovers siblings by this suffix. An unnumbered main
file can also have a second, unnumbered file containing only the PLE table.
Use basenames without paths or whitespace. Other quantizations may coexist
in the same directory when using `custom`.

| Source | Required keys per item |
|---|---|
| Pre-staged, default hash verification | `name`, `sha256` |
| Pre-staged, hash verification disabled | `name` |
| Downloads enabled | `name`, `size`, `sha256` |

Use positive integer byte counts for `size` and a quoted 64-character hex
digest from a trusted source for `sha256`. Declared sizes are always checked.
For downloads set `ct_runtime_strata_download_models: true` and point
`ct_runtime_strata_mirror_url` at the HTTP(S) directory containing the files.
Allow space for the pending files plus the configured reserve.

The release's direct loader requires `qwen4exp` with the 35B-A3B `q4_lite`
geometry, 256 experts, merged tensors and a single PLE table. The role finds
the table by tensor name. Dense weights used to prepare the maps must be in
the first file. GGUFs requiring a full pack, such as NVFP4 experts or Prism,
are unsupported. Model naming and SHA-256 alone cannot establish the
behavior of a fine-tune.

```bash
ansible-playbook -i inventory/ playbooks/runtime_strata.yml --limit ct-strata --check
ansible-playbook -i inventory/ playbooks/runtime_strata.yml --limit ct-strata
```

Check mode validates the file list and policy. Deployment inspects the GGUF
headers and runs Strata's preparation tool before writing the server config.
Switching weights reuses the Qwen4 service, selects a local cache for the new
files and restarts the service. To revert, restore the previous inventory and
reapply. For the built-in selection remove `model_files`, restore the pinned
directory and omit `model_profile`.

## Nano from an HTTP mirror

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
at the snapshot below the mount. By default the role verifies SHA-256 on each run.

## Read directly from NFS

Use the [common NFS example](../../examples/model-nfs/README.md). Prepare
the PVE bind with `playbooks/model_storage.yml` for an unprivileged guest,
or choose a direct mount on an authorized guest. Pass the same
`ct_model_nfs` mapping to `playbooks/runtime_strata.yml` along with these
variables for an existing Nano snapshot. For Qwen4 use its example above.

```yaml
ct_runtime_strata_download_models: false
ct_runtime_strata_model_dir: "{{ ct_model_nfs.path }}/huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview"
```

The guest verifies the export before deployment. On NFS the Strata account
reads the files for validation so a root-squashed client can use pre-staged
weights. Ensure that account has read and traversal access.

After independently verifying a trusted, immutable export, set
`ct_runtime_strata_verify_model_hash: false` to skip the full read. File presence, declared sizes and
format checks still apply. Corruption can go undetected.
Downloads always require the pinned SHA-256.
Startup checks the export and mode again.
Mirror repairs need a writable share that permits root-owned transfers.

### Deploy Nano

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

The [v0.2.46 server](https://github.com/Niko1221/Strata/blob/v0.2.46/terminal/serve/server.py#L5411-L5430)
applies the 1,024-token threshold for parking conversations in RAM even
when no explicit cache budget is set, if the engine supports the flag.
This protects a long conversation from eviction by short title or summary
requests. For Qwen4, leave `ct_runtime_strata_qwen4_conversation_cache_min_tokens`
unset for upstream behavior, set a token threshold up to the context length,
or set zero to make short conversations eligible as well. This option does
not allocate a cache or change the context limit.

With `ct_runtime_strata_binary` set, select the new native executable yourself.
Use a new path for the update so the unit changes and systemd restarts the
service. For Nano the role checks CLI capabilities and leaves version selection to you.

## Startup and recovery

The role checks the requested CUDA devices before a build or download. On
**every service start**, systemd also runs the same driver and virtual
memory checks as the Strata user, after any configured NFS check. Each
attempt uses a new process so a failed CUDA initialization can be retried.
The default wait is 120 seconds with probes 5 seconds apart. Set
`ct_runtime_strata_gpu_wait_timeout: 0` for one immediate probe. The
service keeps the requested GPU list even when only a subset is visible.

Systemd restarts a failed process after 15 seconds and allows three starts
in 600 seconds, including the first start. After hitting the limit it stays
failed. Check the host driver and device count, then check CT passthrough,
permissions and the model mount. An empty file at a GPU device path can
indicate a missed bind mount at CT boot. Fix the underlying issue before
resetting the limit. The role never changes host PCI settings or restarts a CT.

For Qwen4, inspect the following on the guest. Use `strata-nemochonk` for
Nano, or the configured service name without `.service`.

```bash
unit=strata-qwen4
systemctl show "$unit.service" -p ActiveState -p Result -p NRestarts
journalctl -b -u "$unit.service" -u "$unit-watchdog.service" -n 80 --no-pager
tail -n 80 "/var/log/strata/$unit/engine.log"
# Only after fixing the fault, if the unit hit its start limit
systemctl reset-failed "$unit.service" && systemctl start "$unit.service"
```

The engine log captures stderr including failures before the Python API is
ready. The role installs a logrotate policy that checks for 32 MiB on each
rotation run and retains three compressed copies. Protect logs as potentially
sensitive. Disabling file logging leaves previous files on disk.

The `<unit>-watchdog.timer` checks local `/health` every 30 seconds after
a 600-second startup grace period. It checks the model and family and
requires `loaded: true` for the Python server even with HTTP 200. After
three consecutive failures in the same activation it requests a restart
only if the unit is still running. It respects manual stops and start
limits. A native Nano server can be busy generating a reply and unable to
answer health checks. Its response timeouts alone do not trigger restarts,
so a hung native server can require manual recovery. The Python server
counts timeouts. Set `ct_runtime_strata_watchdog_enabled: false` to remove
the timer, including when intentionally unloading the model. To disable
both recovery paths, also set `ct_runtime_strata_restart: "no"`.

## Optional API key

Authentication defaults to off on loopback. To require a single bearer
token on the OpenAI API, store a random token in Ansible Vault and reference
it in inventory. Keep the value out of command lines.

```yaml
ct_runtime_strata_api_key: "{{ vault_strata_api_key }}"
```

Use a nonempty bearer token without spaces, commas or newlines. Strata
reserves `none` for disabling authentication. The role rejects this value
and writes the token to `/etc/strata/<unit>/api.env` as root with mode
0600. Systemd passes it to the server environment. Restrict access to the
service account. Reapply to rotate the token, or set the variable to `""`
to disable authentication and remove the managed secret. Both changes
restart the service.

Authenticated Nano runs the native engine using its `--serve` protocol
behind Strata's Python server. This requires the same Git and Python package
access as Qwen4, even with an external executable. The tokenizer cache stays
in the service home. The role verifies that anonymous `/v1/models` gets
401 and uses the token for the model list and optional chat test. The
`/health` endpoint remains public. For remote access, restrict the listener
and use TLS at a reverse proxy or an SSH tunnel. The role serves plain HTTP.

## Variables

All keys below have the prefix `ct_runtime_strata_`. See [defaults](defaults/main.yml).

| Suffix | Default | Purpose |
|---|---|---|
| `model_family`, `model_format` | `nemochonk`, derived | Supported pairs are `nemochonk` / `safetensors` and `qwen4` / `gguf`. |
| `model_profile` | `pinned` | Use the built-in file list or select `custom` for Qwen4 GGUF. |
| `model_files` | `[]` | Ordered list of custom files with `name` and optional or required `size` and `sha256` as described above. |
| `download_models` | true if mirror set | Allow repairs from the configured mirror. False requires a complete staged directory. |
| `verify_model_hash` | true | Verify SHA-256 of existing files on each run. |
| `binary` | empty | Existing native executable path. Empty builds the pinned source as the service user. |
| `cuda_home`, `cuda_arch`, `build_jobs` | `/usr/local/cuda`, `"86"`, 2 | Build toolkit, CMake SM target for RTX 3090, parallel jobs. |
| `ld_library_path` | CUDA and NVIDIA library paths | Used for CUDA probes, build, CLI and service. |
| `user`, `group`, `home` | `strata`, `strata`, `/var/lib/strata` | Dedicated runtime account and build workspace. |
| `supplementary_groups` | `[]` | Append existing guest groups for GPU access. |
| `service_name` | `strata-<family>.service` | Dedicated systemd unit. |
| `model_mount`, `model_dir` | `/mnt/models`, profile subdirectory | Mount and absolute local model directory. |
| `mirror_url`, `download_timeout` | empty, 600 | Optional HTTP(S) directory without credentials or query string, socket timeout in seconds. |
| `storage_reserve_gib` | 5 | Extra free space required when downloading. |
| `served_model_name` | `nemochonk-nano` or `qwen4` | Model ID for OpenAI clients. |
| `bind_host`, `port` | `127.0.0.1`, 8310 or 8311 | IPv4 listener. See [optional API key](#optional-api-key). |
| `gpu_ids` | `[0, 1]` | Distinct indices, up to two for Nano or four for Qwen4. |
| `vram_reserve_gib` | 1.5 | Per-GPU headroom for expert cache sizing. This does not cap total GPU memory. |
| `context`, `kv` | 524288, profile KV | Combined limit. Nano uses `q8_0` (also `bf16`, `q4_0`), Qwen4 uses `int8` (also `fp16`). |
| `kv_init` | `context` | Nano initial KV allocation in tokens, from 256 through `context`. |
| `qwen4_conversation_cache_min_tokens` | `null` | Qwen4 only. Override the minimum conversation length for RAM caching. |
| `kv_resident` | 32768 for Qwen4 at 64K or longer, else 0 | GPU-resident KV window for Qwen4. Zero disables streaming. |
| `mtp` | false | Nano only. Use the embedded speculative head at depth 2 when enabled. |
| `readiness_retries`, `readiness_delay` | 120, 5 | Health retries and seconds between retries. |
| `test_generation` | false | Send one short completion after the API checks. Enabled in the example. |
| `api_key` | empty | Optional single bearer token for both profiles. |
| `gpu_wait_timeout`, `gpu_wait_interval` | 120, 5 | Startup GPU wait budget and retry interval in seconds. |
| `restart`, `restart_sec` | `on-failure`, 15 | Systemd restart policy (`on-failure`, `always`, `"no"`) and delay in seconds. |
| `start_limit_interval_sec`, `start_limit_burst` | 600, 3 | Start limit window and allowed starts. Zero seconds disables rate limiting. |
| `engine_log_enabled` | true | Save and rotate engine stderr. |
| `watchdog_enabled` | true | Install and enable the per-service timer. |
| `watchdog_interval`, `watchdog_timeout` | 30, 5 | Seconds between probes and per-probe deadline. |
| `watchdog_failure_threshold`, `watchdog_startup_grace_period` | 3, 600 | Consecutive failures before restart and seconds to skip after activation. |

## Nano acceptance

By default the service maps the full context at startup. Strata
[fixed a VRAM reserve issue in v0.2.39](https://github.com/Niko1221/Strata/issues/10711#issuecomment-7974422537)
that affected fresh 522K requests during elastic growth. To start with a smaller
KV cache on v0.2.46, set `ct_runtime_strata_kv_init: 4096`. The service keeps
`--elastic 1` and the same `--ctx` limit. The engine can use the available
VRAM for experts. Test retrieval on a fresh long request before relying on it.

For standalone Nano, check the active context, GPU count and served ID on the CT.
Authenticated Nano reports `family: nemochonk`, `loaded: true` and `max_context`
through the Python server. The model list examples assume authentication is off.

```bash
curl -fsS http://127.0.0.1:8310/health
curl -fsS http://127.0.0.1:8310/v1/models
journalctl -u strata-nemochonk.service -b --no-pager -n 80
```

Expect `max_ctx` of 524288 and `gpus` of 2 for this profile. The health
response and short chat test do not measure accuracy or throughput at 512K.
Reapply unchanged to verify that no restart or download is needed.

## Shared service supervision

Use [`ct_runtime_supervision`](../ct_runtime_supervision/README.md) to configure
CUDA startup checks and the worker health timer. Both features are enabled by default.
