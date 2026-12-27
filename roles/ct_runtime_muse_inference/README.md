# Role `ct_runtime_muse_inference`

Deploy [Meta Muse Inference](https://github.com/meta-models/muse-inference/tree/v0.1.0rc7)
as a systemd service in an existing NVIDIA CT. The role installs the Linux CUDA
wheel and serves Glimmer 1.5 or 1.0 through the OpenAI-compatible chat API.
GPU deployment validation is pending.

## Prerequisites

- Debian 12/13 or Ubuntu 24.04 on x86-64 with systemd, Python 3.11+ and glibc 2.34+.
- Connect as root or with working administrative access. The role installs
  `sudo` inside the CT before Ansible switches to the Muse user for GPU checks,
  catalog pulls and local file checks. This also covers minimal CTs accessed
  over root SSH. The Muse user receives no sudo privileges.
- A host driver supporting CUDA 13.2, with working NVIDIA device nodes, driver
  libraries and permissions **inside the CT**. The wheel bundles its worker and
  CUDA runtime. The role leaves the host driver and toolkit alone.
- Free GPU memory for the selected export, context and concurrent sessions.
  Check both CT disk space and the [backing storage pool](../../docs/troubleshooting-ct-storage.md).
  Provide guest access to APT, PyPI and, for initial catalog downloads, Hugging Face.
  Follow the model publisher's license and access requirements.
- Use a dedicated CT or separate port, account, paths and GPU allocation. Muse and
  vLLM both default to port 8000. Selecting a GPU does not reserve VRAM.

## Deploy

The [playbook](../../playbooks/runtime_muse_inference.yml) uses this role directly.
It invokes `ct_runtime_common` with its own account, directories and venv.

```yaml
- hosts: ct_targets
  become: true
  roles:
    - role: ktooi.pve_inference.ct_runtime_muse_inference
      vars:
        ct_runtime_muse_inference_variant: cuda-int4-text
        ct_runtime_muse_inference_concurrency: 1
```

For a vision-capable deployment, copy [the example](../../examples/muse-inference/glimmer-vision.yml)
to the target CT's host vars. It selects port 8100 and enables a text generation
probe. Target only the intended CT.

```sh
ansible-playbook -i inventory.ini playbooks/runtime_muse_inference.yml --limit muse-ct --check
ansible-playbook -i inventory.ini playbooks/runtime_muse_inference.yml --limit muse-ct
ansible-playbook -i inventory.ini playbooks/validate.yml --limit muse-ct
```

Check mode validates declarations without installing packages or contacting the
Hub. On deployment the role checks GPU access as the service account, installs
the pinned wheel, prepares the export and validates the generated TOML with
that wheel. Package, selection, managed asset, environment and configuration
changes notify one restart before readiness checks. Reapply after changing
settings. Removing an entry does not delete cached models or old service units.

### Interrupted PyPI downloads

If pip reports `incomplete-download`, rerun the playbook from the beginning.
The install task gives stalled connections 120 seconds and enables download
resumption within a single pip invocation on pip 25.1 or later. A server that
cannot serve byte ranges may send the whole wheel again. Older pip versions
ignore `PIP_RESUME_RETRIES`. The role also retries the installation once after
an interrupted transfer, timeout, temporary DNS failure or refused connection. A fresh invocation
can reuse cached packages but may need to start the partial file over.

If pip reports `Temporary failure in name resolution` or `Connection refused`,
test the index and the file host from inside the CT. FastAPI version
backtracking can also occur when pip cannot read a dependency's index page.

```sh
for url in https://pypi.org/simple/typing-extensions/ https://files.pythonhosted.org/; do
  curl -sSI --max-time 15 -o /dev/null -w '%{http_code}\n' "$url"
  RES_OPTIONS=single-request-reopen curl -sSI --max-time 15 -o /dev/null -w '%{http_code}\n' "$url"
done
```

An HTTP response from the file host confirms connectivity to that host.
If the second probe consistently resolves failures, set this host variable
on the affected CT.

```yaml
ct_runtime_muse_inference_resolver_options: single-request-reopen
```

You can also append `-e ct_runtime_muse_inference_resolver_options=single-request-reopen`
to the playbook command to test it without replacing the GPU environment mapping.
This [glibc resolver option](../../docs/troubleshooting-hf-network.md) applies
to the Muse probes, both pull transports, the service and pip. A nonempty value
overrides `ct_runtime_muse_inference_environment.RES_OPTIONS`. The empty default
preserves any value in the mapping. Only `RES_OPTIONS` from the resulting
environment is passed to the privileged pip task. CT-wide DNS settings stay
unchanged. If both probes fail, check CT DNS, firewall and proxy settings.

### Install Python packages without CT access to PyPI

On a connected machine matching the CT's Python, architecture and Linux ABI,
collect the pinned package and all its dependencies in an empty directory.

```sh
mkdir muse-wheels
python3 -m pip download --only-binary=:all: -d muse-wheels muse-inference==0.1.0rc7
(cd muse-wheels && sha256sum *.whl > SHA256SUMS)
```

Transfer the directory to a trusted, root-controlled location on the CT.
Verify it with `(cd /opt/muse-wheels && sha256sum -c SHA256SUMS)`, then set
the following host variable and rerun the playbook.

```yaml
ct_runtime_muse_inference_pip_wheelhouse: /opt/muse-wheels
```

This selects `--no-index` and wheels only. Missing packages fail the install.
APT and initial model downloads still need their own sources. For local model
files see the CUDA export instructions below.

## Model sources

**Catalog.** The role runs `muse-inference pull` as the service user on each
deployment. Muse verifies and reuses complete cached downloads. Switching
between cached variants updates the saved selection and restarts the service.
The service runs `muse-inference serve --config …` with the same home, data
directory, HF cache and GPU visibility. The pinned wheel's Glimmer 1.5 catalog
follows a release branch on first download. Pinning the package alone does
not pin a Hub revision.

Glimmer 1.5 accepts `cuda-int4-text` or `cuda-int4-text-vision` on SM80+.
The corresponding `cuda-nvfp4-*` exports require SM120. Automatic selection
uses INT4 on SM80–119 and NVFP4 on SM120. Choose INT4 explicitly on SM121+.
See [the catalog subset](vars/main.yml) for Glimmer 1.0 CUDA variants.

### DNS failures and refused connections during pull

Keep the cache if an incomplete snapshot error includes `Temporary failure in
name resolution` or `[Errno 111] Connection refused`. The two errors share a
limit of two retries per transport by default. After an Xet fallback the
retries stay on standard HTTPS. Persistent failures stop deployment before
the service restart. Longer HTTP timeouts cannot repair a refused connection.

For Glimmer 1.5, compare metadata requests from inside the CT using the Muse
user and the installed Hub client. This fetches no weights. The example uses
the default paths and public endpoint. If using a proxy or alternate
`HF_ENDPOINT`, apply the same settings as the role to both probes.

```sh
cat /etc/resolv.conf
for options in '' single-request-reopen; do
  echo "RES_OPTIONS=$options"
  sudo -u muse-inference env RES_OPTIONS="$options" HF_HOME=/var/lib/muse-inference/huggingface \
    /opt/muse-inference/venv/bin/python - <<'PY'
from huggingface_hub import HfApi
repo = "meta-models/Muse-Glimmer-1.5-30B-ExecuTorch"
print(HfApi().model_info(repo, revision="main", timeout=15, token=False).sha)
PY
done
```

If only the second request reliably prints a commit, set
`ct_runtime_muse_inference_resolver_options: single-request-reopen` on the CT's
inventory host and rerun the playbook. If both fail to resolve, check the CT's DNS servers and routing.
For a persistent refusal, check the configured proxy and outbound TCP 443
from the CT to the Hub. The error alone cannot identify which system refused
the connection. A successful metadata request still requires HTTPS access to
the file redirect destinations for downloads. If CT access remains blocked,
use a [local mirror](#download-glimmer-15-int4-vision-from-a-local-mirror)
or the SSH staging procedure below.

### Stage Glimmer 1.5 INT4 vision from a connected machine

For an initial deployment blocked at `pull`, use the
[staging script](../../examples/muse-inference/stage-glimmer-vision.sh) on a
trusted Linux x86-64 machine with Python 3.11+, glibc 2.34+, Hub access and
SSH access to the CT. Use the default role paths and account, GNU tar on
both machines and a CT login that can run `sudo -n -u muse-inference tar`.
Check space for the full export on both sides **in addition** to any partial
downloads. Keep the service stopped and avoid concurrent pulls during transfer.

```sh
python3 -m venv ~/.venvs/muse-stage
~/.venvs/muse-stage/bin/python -m pip install 'muse-inference==0.1.0rc7'
PATH="$HOME/.venvs/muse-stage/bin:$PATH" bash examples/muse-inference/stage-glimmer-vision.sh root@muse-ct
```

The script uses a dedicated cache under `~/.cache/muse-glimmer-vision-stage`
and the wheel's catalog revision (`main` on first pull). It streams the
verified model cache, relative links, branch reference and Muse verification
records over SSH. It excludes credentials, partial downloads and the source
machine's model selection. It can replace matching cache files on the CT.
If SSH fails, rerun the script before deploying.

Rerun the original playbook with `ct_runtime_muse_inference_variant: cuda-int4-text-vision`.
Muse rechecks all three files and writes the CT's selection. To require offline
verification, add `HF_HUB_OFFLINE: "1"` to the role environment. Remove it
before fetching another export from the Hub. APT and pip still need sources.

### Xet transfer failures

When a catalog pull reports `CAS Client Error` with `error sending request for url`
or `error decoding response body`, the role retries the same Muse command
with `HF_HUB_DISABLE_XET=1`. It switches transports at most once per deployment.
This uses the Hub's standard HTTPS downloader for that attempt. The service
account, cache, variant and Muse checksum verification stay the same.
Authentication failures and checksum mismatches stop the deployment.
An explicit `HF_HUB_DISABLE_XET` setting in the role environment takes
precedence and disables automatic transport switching.

If the CT repeatedly fails to reach `cas-server.xethub.hf.co`, start with HTTPS
directly to avoid waiting for the Xet client to exhaust its internal retries.
Merge these **string** values into the existing host environment mapping,
preserving any GPU and resolver options.

```yaml
ct_runtime_muse_inference_environment:
  HF_HUB_DISABLE_XET: "1"
  HF_HUB_DOWNLOAD_TIMEOUT: "120"
  HF_HUB_ETAG_TIMEOUT: "60"
```

The timeouts are in seconds for HTTP transfers and metadata requests.
Keep the existing cache. Complete files can be reused, but a partial file
may need to download again. HTTPS still requires access to the Hub and its
redirect destinations. Check CT and backing-pool space before retrying.

### Local models

**Local CUDA export.** Set an absolute `.pte` path, keep its matching
`aoti_cuda_blob.ptd` beside it and supply `pos_embed.bin` for a vision export.
Set `ct_runtime_muse_inference_local_vision: true` to require the vision file.
The service account checks that all required files are readable, nonempty
regular files and rejects unexpanded Git LFS pointers. This checks the files
on disk. Verify image inputs separately. Leave `variant` empty.
The role skips Hub selection in this mode.

```yaml
ct_runtime_muse_inference_model: glimmer_1_5
ct_runtime_muse_inference_local_model: /srv/models/glimmer/model.pte
ct_runtime_muse_inference_dflash: false
```

To provision these files during deployment, set `ct_runtime_muse_inference_artifacts`
to a list of [ct_model_artifacts](../ct_model_artifacts/README.md) entries.
Use one revision-pinned URL, absolute destination and trusted SHA256 per file.
Externally replacing unmanaged files at the same paths requires a service restart.
Enable DFlash only for a compatible export. ROCm `.ptn`, Metal, vLLM LoRA,
tensor parallelism and vLLM-specific flags are outside this CUDA wheel workflow.

### Download Glimmer 1.5 INT4 vision from a local mirror

Use the [Git LFS checkout and HTTP mirror instructions](../../examples/muse-inference/README.md)
and [mirror host variables](../../examples/muse-inference/glimmer-vision-mirror.yml).
The CT fetches only three files from the mirror, verifies their SHA-256
digests and runs Muse with a local model path. The example preserves the
Glimmer 1.5 CUDA DFlash profile. It requires SM80+ and a vision-capable
program. The role passes the resolver override to managed file downloads.
No Hub token or catalog selection is required. APT and pip still need sources.

## Configuration

All suffixes below use the prefix `ct_runtime_muse_inference_`.
[Defaults](defaults/main.yml) take shared `ct_runtime_launcher_` values for
`model`, `served_model_name`, `bind_host`, `port`, `context_length` and
`max_num_seqs` (mapped to `concurrency`) when defined. Role-specific settings
take precedence. No shell command or generic launcher argument string is evaluated.

| Suffix | Default | Meaning |
|---|---|---|
| `version` | `0.1.0rc7` | Exact PyPI release. Check the catalog, configuration and pull behavior before changing it. |
| `pip_timeout` | `120` | Socket timeout in seconds, positive integer |
| `pip_retries` | `8` | Connection retries per pip request |
| `pip_resume_retries` | `5` | Attempts to resume or restart a partial download on supported pip versions |
| `pip_install_retries` | `1` | Additional Ansible attempts after transfer errors. Set to zero to disable task retries. |
| `pip_wheelhouse` | empty | Absolute directory of trusted wheels on the CT. Empty uses the configured pip index. |
| `pull_network_retries` | `2` | Additional attempts per transport for temporary DNS failures and refused connections. Zero disables these retries. Inherits the previous `pull_dns_retries` value when set unless explicitly overridden. |
| `model` | `glimmer_1_5` | Catalog name or local tokenizer profile, also accepts `glimmer_1_0` |
| `variant` | empty | Automatic catalog selection or explicit CUDA variant |
| `local_model`, `tokenizer` | empty | Local program and optional absolute tokenizer directory. Bundled tokenizer follows the profile. |
| `local_vision` | `false` | Require a readable, nonempty `pos_embed.bin` beside the local CUDA export. Requires `local_model`. |
| `artifacts` | `[]` | Managed files for a local export |
| `served_model_name` | profile ID | API ID, normally `glimmer_1_5` or `muse-glimmer-30B` |
| `bind_host`, `port` | `127.0.0.1`, `8000` | Listener. Restrict access with a firewall or authenticating proxy before exposing it. |
| `context_length`, `concurrency` | `8192`, `4` | Tokens per conversation (>1), sessions (1–64) |
| `evict_idle_sessions` | `false` | Allow Muse to release the least recently used idle session when all session slots are taken. Requires clients to send full history. |
| `default_max_tokens` | `0` | Reply limit if omitted by the client. Zero uses available context. |
| `prefix_cache_entries`, `prefix_checkpoint_prompt_end` | `8`, `every` | Zero disables caching. Checkpoint on `initial` or `every` turn. |
| `kv_storage` | empty | Worker default or `fp32`, `q4_gs32_zpf16`, `q4_1` as supported by the chosen worker |
| `dflash`, `dflash_n_draft` | `null`, `null` | Inherit export defaults or set a boolean and 0–15 draft tokens. Zero uses the export maximum. |
| `helion_kernels` | `true` | Allow matching CUDA prefill kernels |
| `user`, `group` | `muse-inference` | Dedicated unprivileged identity |
| `supplementary_groups` | `[]` | Append existing GPU access groups when required |
| `home`, `hf_cache_dir` | `/var/lib/muse-inference`, `<home>/huggingface` | Writable service state and HF_HOME |
| `hf_token` | empty | Optional Vault-backed HF_TOKEN for the pull command only. Omitted from files and masked in task output. |
| `venv`, `config_dir` | `/opt/muse-inference/venv`, `/etc/muse-inference` | Keep these root-managed paths outside writable service directories. |
| `environment` | `{}` | Single-line string values such as `CUDA_VISIBLE_DEVICES` or `LD_LIBRARY_PATH`. Keep secrets out. |
| `resolver_options` | empty | Optional single-line glibc `RES_OPTIONS` override for pip, probes, pull and serve |
| `require_nvidia_smi` | `true` | Require GPU inventory from `nvidia-smi -L`. CUDA driver initialization is always checked. |
| `service_name` | `muse-inference.service` | systemd unit |
| `systemd_restart`, `systemd_restart_sec` | `on-failure`, `5` | Restart policy (`on-failure`, `always`, or quoted `no`) and delay |
| `systemd_log_to_files` | `false` | Journal by default. If enabled, append to stdout.log and stderr.log in `/var/log/muse-inference`. Configure log rotation separately. |
| `watchdog_enabled` | `true` | Install the periodic worker check. Set to `false` and reapply to disable and remove it. |
| `watchdog_interval` | `30` | Seconds before the first check and between a completed check and the next one |
| `watchdog_timeout` | `5` | Maximum seconds for one local HTTP probe |
| `watchdog_failure_threshold` | `3` | Consecutive failed checks before restarting a running Muse service |
| `watchdog_startup_grace_period` | `300` | Skip checks for this many seconds after each service start. Zero disables the grace period. |
| `check_ready` | `true` | Require healthy worker and expected model ID |
| `readiness_retries`, `readiness_delay`, `readiness_timeout` | `60`, `5`, `5` | Health retries, delay and HTTP timeout in seconds |
| `check_inference`, `inference_timeout` | `false`, `120` | Optionally require a nonempty chat reply within the timeout in seconds. Requires readiness checks. |
| `inference_capacity_retries` | `3` | Additional chat probes, one second apart, only for HTTP 429 with code `capacity_exhausted`. Zero disables retries. |

## Session capacity and OpenCode

Muse 0.1.0rc7 uses `concurrency` for both session slots and in-flight requests.
OpenCode can send a conversation ID in `x-session-affinity`. The standalone
server keeps that named session after a reply. With one slot, another chat
or the role's anonymous generation probe can receive HTTP 429
`Session capacity exhausted` even when `/health` and `/v1/models` return 200.
Increasing `context_length` does not add slots. Increasing `concurrency` can
require more GPU memory.

For a CT where **all clients resend the complete conversation** on each turn,
add this setting to the CT host vars and reapply the playbook.

```yaml
ct_runtime_muse_inference_evict_idle_sessions: true
```

This changes the systemd command and restarts Muse once, clearing existing
in-memory sessions. The role uses the pinned wheel's Python serving API for
CUDA `.pte` exports because the standalone CLI does not expose this option.
When a new request needs a slot, Muse can discard an idle session's cached
state and rebuild it later from the client's history. Even a deployment
probe can evict an idle session. Active sessions remain protected. When all
slots are busy, the probe retries briefly and fails if capacity stays exhausted.
The watchdog checks only worker health and does not restart Muse on a chat 429.

To keep named sessions, leave eviction disabled. Close a known, unused
session from the CT with `curl -fsS -X DELETE "http://127.0.0.1:8000/v1/sessions/$session_id"`
using its actual ID and port. To check only health and the served model
during a deployment, pass `-e '{"ct_runtime_muse_inference_check_inference":false}'`.
This skips generation and leaves existing sessions in place.

## Automatic worker recovery

If the main process exits with an error, systemd applies `Restart=on-failure`
by default. In Muse 0.1.0rc7 the HTTP process can remain active after a worker
crash and still list the model at `/v1/models`. The role installs a separate
systemd timer that checks `/health` even when deployment readiness checks are
disabled. It sends no inference requests and needs no Hub credentials.

After the startup grace period, each check requires HTTP 200 and JSON
`{"status":"ok"}`. A successful response clears the failure count. At the
threshold the probe rechecks the service activation and requests a systemd
`try-restart` to reload the model. This interrupts in-flight requests. The
timer skips stopped services and discards failures from previous activations.
Changing only the watchdog settings does not reload the model.

Allow enough grace time for cold starts. A persistent fault such as insufficient
VRAM can cause repeated restarts. Inspect the journal and correct the cause.
The watchdog cannot detect a generation failure while `/health` remains healthy.
To turn it off, set `ct_runtime_muse_inference_watchdog_enabled: false` and
reapply the playbook. This leaves the main process restart policy unchanged.

## Verify in the CT

Use the actual port and ID returned by the service. These commands use role defaults.

```sh
systemctl status muse-inference.service
systemctl list-timers muse-inference-watchdog.timer
journalctl -u muse-inference-watchdog.service -n 30 --no-pager
journalctl -u muse-inference.service -n 100 --no-pager
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/v1/models
curl -fsS http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"glimmer_1_5","messages":[{"role":"user","content":"Say hello."}],"reasoning_effort":"low","max_tokens":256}'
```

For the separate `validate.yml` playbook, set `ct_validate_check_service_name`
to the Muse unit and `ct_validate_check_api_url` to its health URL. That playbook
also expects a working GPU command. If driver initialization fails, check the
CT's device permissions and matching host libraries before retrying. For OOM
failures first lower concurrency and context. Verify image inputs separately
for a vision deployment. Reapply unchanged inventory and check for zero changes.

## Shared service supervision

Use [`ct_runtime_supervision`](../ct_runtime_supervision/README.md) to configure
CUDA startup checks and the worker health timer. The watchdog is enabled by default. GPU startup checks are opt-in.
