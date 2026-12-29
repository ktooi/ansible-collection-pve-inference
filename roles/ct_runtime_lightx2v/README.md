# ct_runtime_lightx2v

Run [LightX2V 0.6.1](https://github.com/ModelTC/LightX2V/tree/43c6a11bb65b7357f06e9603fa92249bc16b484e)
as a resident video super-resolution service. This role covers the
[RelayVSR runners](https://github.com/ModelTC/LightX2V/blob/0.6.1/scripts/relayvsr/README.md)
and the native asynchronous task API. GPU deployment acceptance is pending.

## Choose the native model

| Model class | Source and files | Native scale | Requested ratio |
|---|---|---|---|
| `relayvsr_x2` | [LightX2V](https://huggingface.co/lightx2v/RelayVSR_X2/tree/bdaba6f33b6ec0b7f8a7d0c32c871e2539d1193b) · `wan_x2.safetensors`, `flash_x2.safetensors` | 2× | 1–2 |
| `relayvsr_x4` | [Original RelayVSR](https://huggingface.co/kopper/RelayVSR/tree/751954dc8adf34aa1d636a39fc548b9089703c85) · `wan.safetensors`, `flash.safetensors` | 4× | 1–4 |

Each pair needs about 9.5 GiB. The 4× model computes at 4× even when asked for
2× and then downsamples. Prefer the native 2× model when targeting 2× output.
LightX2V accepts fractional ratios and rounds video dimensions down to even
pixels. Omit `size`. The server defaults to a ratio of 2 for both models.

## Prepare the CT

- Target an existing Debian 12/13 or Ubuntu 24.04 x86-64 CT in `ct_targets`.
  Provide an Ampere or newer NVIDIA GPU and a driver compatible with CUDA
  12.8. The CT must expose the driver libraries and device nodes. The role
  leaves PVE storage, passthrough and driver configuration unchanged.
- Allow space for the virtual environment (about 7.4 GiB on Python 3.12),
  temporary downloads, build tools and video files. Monitor the physical
  pool on the PVE host with `pvesm status` and `lvs`. Thin provisioning can
  hide a full pool from the guest. Keep extra room for video outputs, audio
  muxing, other guests and snapshots. Outputs persist across restarts.
- Allow GitHub and PyPI access during installation. The role checks out the
  pinned commit, installs a [RelayVSR dependency set](files/requirements.txt)
  in a dedicated venv, then tests CUDA, the PyAV encoder and imports as the
  service account. The upstream package still reports version 0.5.0.
- Start with one idle GPU and a short, low-resolution input. With block
  offload, Wan blocks use host RAM and the Flash component stays on the
  GPU. Large inputs can still exhaust VRAM. Compilation and the upstream
  high-resolution warmup are opt-in.

## Supply weights

`ct_runtime_lightx2v_model_source` selects one of these modes.

- **local** verifies both existing files in `model_dir`. This default works
  with a read-only share. Use regular files without symlinks.
- **hub** downloads the pinned revision directly from Hugging Face.
- **mirror** appends the repository name and filenames to `mirror_url`. The
  URL must be an HTTP(S) root without credentials, query or fragment.
  Mirror downloads bypass proxies.

The two download modes require a dedicated filesystem mounted at `model_mount`
inside the CT. Allow at least 15 GiB free for one initial pair including
the default reserve. The role calculates SHA-256 on each run, fetches only
missing or damaged files via `ct_model_artifacts`, and checks checkpoint
metadata with the upstream loader. Digests and sizes are in [vars](vars/main.yml).

To populate a mirror serving `/srv/www`, run the command for the selected
pair on the mirror host with the Hugging Face CLI installed.

```bash
root=/srv/www/huggingface.co
hf download lightx2v/RelayVSR_X2 wan_x2.safetensors flash_x2.safetensors \
  --revision bdaba6f33b6ec0b7f8a7d0c32c871e2539d1193b --local-dir "$root/lightx2v/RelayVSR_X2"
# Alternative for native 4×
hf download kopper/RelayVSR wan.safetensors flash.safetensors \
  --revision 751954dc8adf34aa1d636a39fc548b9089703c85 --local-dir "$root/kopper/RelayVSR"
```

## Deploy

Copy [2× Vars](../../examples/lightx2v/relayvsr-x2.yml) or
[4× Vars](../../examples/lightx2v/relayvsr-x4.yml) and set the mirror root
and GPU indices. For a direct Hub deployment, a minimal Vars file is

```yaml
ct_runtime_lightx2v_model_cls: relayvsr_x2
ct_runtime_lightx2v_model_source: hub
ct_runtime_lightx2v_gpu_indices: [0]
```

Run from a collection checkout on the controller's collection path. Replace
`ct-video` with the selected inventory host.

```bash
ansible-playbook -i inventory/ playbooks/runtime_lightx2v.yml --limit ct-video -e @relayvsr.yml --check
ansible-playbook -i inventory/ playbooks/runtime_lightx2v.yml --limit ct-video -e @relayvsr.yml
```

Check mode validates declarations only. Deployment checks the running model
class, path, process count, queue size and service state. A busy service is
healthy. A change that requires restarting the server interrupts queued and
running tasks. Check `/v1/tasks/queue/status` before changing settings.

### Two GPUs

Use two distinct CUDA indices for the upstream Ulysses sequence-parallel
profile. The service launches two workers with torchrun. Provide working
NCCL and sufficient shared memory. Both workers load model weights. VRAM
requirements depend on resolution and cannot be divided by the GPU count.

```yaml
ct_runtime_lightx2v_gpu_indices: [0, 1]
ct_runtime_lightx2v_cpu_offload: false
```

## Process a video

The API accepts paths on the server and has no authentication. Keep it on
loopback and restrict access to trusted users. Use an SSH tunnel from a
client, for example `ssh -N -L 8350:127.0.0.1:8350 ct-video`. Metrics
always bind to CT loopback. The [example client](../../examples/lightx2v/upscale.py)
requires Python 3 and streams the result to a new file on the client.
Place the input in the CT first and grant the service account read access.

```bash
curl -fsS http://127.0.0.1:8350/v1/service/status
curl -fsS http://127.0.0.1:8350/v1/service/metadata
python3 examples/lightx2v/upscale.py /srv/videos/input.mp4 ./result.mp4 --ratio 2
```

The client defaults to the loaded model's native ratio. It submits
`POST /v1/tasks/video/`, polls `GET /v1/tasks/{id}/status` and downloads
`GET /v1/tasks/{id}/result`. The relative output name resolves under
`<home>/server/outputs`. The CT keeps a copy. A client timeout leaves the
task running. Check the printed status URL before resubmitting.
For diagnostics use `journalctl -u lightx2v.service -b -n 100 --no-pager`
inside the CT.

## Variables

Prefix each name with `ct_runtime_lightx2v_`.

| Suffix | Default | Purpose |
|---|---|---|
| `user`, `group`, `supplementary_groups` | `lightx2v`, `lightx2v`, `[]` | Service identity and optional existing GPU groups. |
| `home`, `install_dir` | `/var/lib/lightx2v`, `/opt/lightx2v` | Writable state and root-owned code/venv. |
| `service_name` | `lightx2v.service` | systemd service with bounded restarts. |
| `driver_library_path` | `/usr/local/nvidia/lib64:/usr/local/nvidia/lib` | Additional library search paths. |
| `model_cls`, `model_source`, `mirror_url` | `relayvsr_x2`, `local`, empty | Native model, source and optional mirror root. |
| `model_mount`, `model_dir` | `/mnt/models`, `<model_mount>/<repo>` | Storage root and model directory below it. |
| `reserve_gib`, `download_timeout` | 5, 600 | Extra free GiB and socket timeout in seconds. |
| `gpu_indices`, `cpu_offload` | `[0]`, true for one GPU | CUDA visibility and block offload. |
| `attention_backend` | `triton` | Local attention. Also accepts `torch_sdpa`. |
| `compile`, `warmup` | false, false | Enable compilation and startup warmup independently. |
| `clip_len` | 16 | Frames per processing window, minimum 2. |
| `video_codec`, `video_crf` | `libx265`, 18 | H.265 or `libx264` with CRF 0–51. |
| `encoder_threads`, `encoder_queue_size` | 4, 4 | Encoder threads and pending frame queue. |
| `bind_host`, `port`, `metric_port` | `127.0.0.1`, 8350, 8351 | IPv4 API listener and separate loopback metrics port. |
| `max_queue_size` | 2 | Total pending and processing requests. |
| `readiness_retries`, `readiness_delay` | 120, 5 | Startup retries and delay in seconds. |
