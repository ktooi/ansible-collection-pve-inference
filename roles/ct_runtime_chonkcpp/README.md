# ct_runtime_chonkcpp

Serve text chat with [V3sr/chonk.cpp v2.4.2](https://github.com/V3sr/chonk.cpp/tree/v2.4.2)
and compatible GGUF models. The upstream launcher configures a
patched llama-server, keeps experts in host memory and caches hot experts
on one selected NVIDIA GPU per worker. The resulting API supports OpenAI clients.

**GPU acceptance pending.** The [upstream Linux measurements](https://github.com/V3sr/chonk.cpp/blob/v2.4.2/docs/LINUX.md)
report 101.90–102.99 decode tokens/s with MTP-2, 16K context and an RTX 3090.
This collection's 512K profile starts with MTP off. See [ADR-009](../../adr/adr-009-chonkcpp.md)
for the deployment assumptions and acceptance criteria.
The [upstream speed tables](https://github.com/V3sr/chonk.cpp/blob/v2.4.2/docs/BENCHMARKS.md)
use short prompts and often speculative decoding. They do not predict 512K latency.

## Prerequisites

- Use a Debian 13 or Ubuntu 24.04 x86-64 CT with systemd and AVX2, FMA, F16C
  and BMI2. The release uses glibc 2.38 symbols.
- Make a CUDA 12.8 compatible driver, `libcuda.so.1` and GPU devices
  available to the service account. The [Linux CUDA release](https://github.com/V3sr/chonk.cpp/releases/tag/v2.4.2)
  includes the CUDA runtime, cuBLAS and SM86 code. Allow about 3 GiB under
  the installation directory for the archive and extracted files. No nvcc
  or nvidia-smi is needed. The launcher receives an explicit VRAM tier.
- Budget at least 64 GiB of RAM for the Q8 target with additional room for
  other workloads. The role checks the estimated RAM against a numeric
  cgroup v2 `memory.max` when available. For multiple workers it also checks
  `MemTotal` in `/proc/meminfo`, even when `memory.max` reads `max`. LXCFS can
  expose the guest limit there. If the CT sees host totals, verify the
  configured limit in PVE separately. The launcher also checks available
  memory at startup. Test with an idle GPU first.
- Provide a separate mounted filesystem in the CT. Check `pvesm status` and
  thin-pool data and metadata usage on the host before downloading. The
  guest sees logical free space only. Allow at least 55 GiB free for a fresh
  Q8 download or 57 GiB with MTP, including the default reserve. Provide
  extra physical headroom for other guests and snapshots.

## Model files

The default target is the [V3sr community conversion](https://huggingface.co/V3sr/NemoChonk-Nano-95B-A7B-chonk-GGUF)
with a Q8_0 trunk and MXFP4 experts. The launcher needs GGUF. Mistral's
original sharded safetensors cannot be passed directly. The [default pins](defaults/main.yml)
come from the [upstream model table](https://github.com/V3sr/chonk.cpp/blob/v2.4.2/README.md#supported-models).
SHA-256 checks identify the published files. They provide no assurance about
the conversion process or model behavior.

On the mirror machine, set `webroot` to the directory exposed by the HTTP server.
The first file is required. Fetch the draft only if enabling MTP.

```bash
webroot=/srv/www
repo=V3sr/NemoChonk-Nano-95B-A7B-chonk-GGUF
dest="$webroot/huggingface.co/$repo"
hf download "$repo" NemoChonk-Nano-95B-A7B-Preview-Q8_0-MXFP4.gguf --local-dir "$dest"
# Optional
hf download "$repo" mtp-NemoChonk-Nano-Q3Kout-Q2Kexp.gguf --local-dir "$dest"
```

Use the actual directory URL in the [512K example](../../examples/chonkcpp/nemochonk-nano-512k.yml).
For new deployments use the [common NFS settings](../../examples/model-nfs/README.md).
The model mount and NFS options inherit `ct_model_nfs`. Remove any
conflicting chonk.cpp overrides. Existing deployments can continue using
the [NFS example](../../examples/chonkcpp/nfs.yml) and
[setup guide](../../examples/chonkcpp/README.md). On a PVE node use
`playbooks/chonkcpp_storage.yml` to mount the export and bind it to an
existing CT during a planned shutdown. Alternatively, set
`ct_runtime_chonkcpp_nfs_mount_in_ct: true` to mount it directly on an
NFS-capable guest. If its PVE generated AppArmor profile blocks mounts,
prepare the privileged CT with the [host-side NFS permission](../ct_instance/README.md#direct-nfs-mounts-in-a-privileged-ct)
and restart it first. The runtime play never changes host policy. With an externally provisioned NFS mount, specify the exact
export and access mode and run only the runtime play.

By default, deployment checks each selected GGUF against its SHA-256.
Disabling verification saves a full read but misses same-size corruption.
Missing or invalid files fail deployment when downloads are disabled.
Keep synced models on a read-only share. Use regular files without symlinks.
The mount must be separate from the installation and home directories.

Local verified transfers use `ct_model_artifacts` as root. NFS transfers run
as the service user. Grant that mapped UID access on the server. NFS and
size-only transfers stream directly into an exclusive sibling staging file
and replace the destination only after validation. Allow one writer and
space for the replacement. All model transfers bypass proxy discovery.
On service startup the guard checks the mount and readable file sizes
without downloading or hashing the model.

For a different compatible Nano GGUF, set the complete mapping with trusted
metadata. This example selects V3sr's Q6_K target in the same repository.

```yaml
ct_runtime_chonkcpp_model:
  name: NemoChonk-Nano-95B-A7B-Preview-Q6_K-MXFP4.gguf
  size: 52189010176
  sha256: f4a6c4bd3ba7295386db7d239c503aa6d2787b4f3acfbf7e5b8bb3540a64869f
```

## Named workers

Use [instances.yml](../../examples/chonkcpp/instances.yml) with the same
runtime playbook for two Nano replicas and one Qwen4 worker. Remove the
Qwen4 entry under `instances` for a two-GPU Nano pool. To run a different
model on each of two GPUs, remove the second Nano replica and adjust
`gpu_index` on Qwen4. Unused model declarations do not trigger downloads.
A minimal pair sharing the default pre-staged weights looks like this.

```yaml
ct_runtime_chonkcpp_models:
  nano:
    model: "{{ ct_runtime_chonkcpp_model }}"
ct_runtime_chonkcpp_instances:
  - {name: first, model_ref: nano, gpu_index: 0, port: 8331}
  - {name: second, model_ref: nano, gpu_index: 1, port: 8332}
ct_runtime_chonkcpp_load_balancer:
  enabled: true
  port: 8320
```

- Each active worker requires a unique name and TCP port. By default,
  reserve a distinct CUDA ordinal per worker.
  `model_ref` selects a named model. `served_model_name` defaults to that
  reference. Replicas using the same public ID must share the same reference,
  family and per-slot context. The example above serves `nano`.
- Worker overrides include `model_family`, `gpu_index`, `vram_tier`,
  `context`, `parallel`, `ubatch`, `cache_mib`, `bind_host` and `port`.
  Omitted tuning and listener settings inherit the top-level values.
  Each process has its own slots and KV cache.
- Each entry in `models` contains a target `model` mapping. Set
  `model_family` to a launcher family such as `nemochonk`, `qwen4-moe`,
  `deepseek-moe`, `glm-loop`, `mixtral` or `generic`. The launcher must
  support the actual model architecture and quantization.
  `model_dir` and `mirror_url` default to the shared settings. Explicitly set
  `download_models: true` using the role prefix when using only per-model
  mirrors. Prefer a verified, read-only [NFS mount](../../examples/model-nfs/README.md).
- For ordinary numbered GGUF splits, use part one as `model` and list the
  remaining files in order under `shards`. The [Qwen4 conversion](https://huggingface.co/V3sr/Qwen4-35B-A3B-chonk-GGUF)
  uses the separate `host_table` mapping for its Engram file in place of
  part two. Supply a matching `draft` mapping to enable speculative decoding
  for that model. The singleton `mtp` switch only applies to singleton mode.
- Each referenced model is checked and staged once. The space check counts
  all missing or damaged files plus one reserve. The default RAM estimate
  counts each worker's files plus 1 GiB, including replicas. The three
  workers in the example need about 148 GiB by this estimate. Budget
  additional memory for runtime overhead.
- Named services are `chonkcpp@<name>.service`. Each gets its own manifest,
  API readiness checks and optional CUDA probe and watchdog. This list
  describes the desired deployment. Set `enabled: false` on one entry or
  omit it to retire that service and its probes. Empty lists are rejected.
  To return to singleton mode remove both the list and the model map and
  disable the router. Keep a custom singleton `service_name` during migration
  so the role can locate the previous unit. Model files remain on disk.
- Schedule a maintenance window when changing assignments. The role stops
  retired and changed workers before starting replacements. Changes to
  shared credentials or the bundle affect every worker. If readiness fails,
  correct the failed configuration and reapply the complete declaration.

### Routing and verification

Keep the worker listeners on loopback. The optional
[router](../ct_runtime_load_balancer/README.md) exposes one API and inherits
the shared `ct_runtime_chonkcpp_api_key`. Use the JSON `model` to select a
pool. The same `X-OpenCode-Session-Id` normally reaches the same healthy
replica. Clients that omit it use least connections. To group related
sessions, configure `affinity_header: X-Session-Affinity` and have the
client send the same value across those requests. The router forwards conversation content unchanged. See [ADR-013](../../adr/adr-013-chonkcpp-instances.md).

With the full example and no API key, check the router and each backend.

```bash
curl -fsS http://127.0.0.1:8320/v1/models
for port in 8331 8332 8333; do curl -fsS "http://127.0.0.1:$port/health"; done
systemctl status chonkcpp@nano-a chonkcpp@nano-b chonkcpp@qwen-a pve-inference-lb-chonkcpp
```

## Deploy

From a collection checkout on the controller's Ansible collections path,
select an existing host in `ct_targets`. Adjust the example's mirror, mount,
GPU index and tier before running. Check mode validates declarations only.

```bash
cp examples/chonkcpp/nemochonk-nano-512k.yml "$HOME/chonkcpp.yml"
# Edit the copy for the CT and mirror.
ansible-playbook -i inventory/ playbooks/runtime_chonkcpp.yml --limit ct-chonk -e @"$HOME/chonkcpp.yml" --check
ansible-playbook -i inventory/ playbooks/runtime_chonkcpp.yml --limit ct-chonk -e @"$HOME/chonkcpp.yml"
```

The role verifies and extracts the pinned archive, checks device visibility
and validates launcher flags before model downloads. Each server has its own
systemd service with bounded restarts. The default listener is loopback.
Use an SSH tunnel or authenticated TLS proxy for other hosts. An optional
Vault-backed API key is stored as a restricted file. Plain HTTP exposes
requests and credentials to anyone able to observe the connection.

### Upgrade from v2.0.1

The [v2.4.2 release](https://github.com/V3sr/chonk.cpp/releases/tag/v2.4.2)
fixes CUDA top-k selection for long contexts. Reapply the runtime playbook
to install the new bundle alongside the old one and restart the service.
Allow about 3 GiB of additional space under `install_dir`. The default GGUF
and optional MTP draft are unchanged. Existing verified files are reused.

- If you set `ct_runtime_chonkcpp_archive_url`, mirror
  [chonk-v2.4.2-linux-x64-cuda.tar.gz](https://github.com/V3sr/chonk.cpp/releases/download/v2.4.2/chonk-v2.4.2-linux-x64-cuda.tar.gz)
  and update the URL. The role checks its [pinned SHA-256](vars/main.yml).
- Check `ct_runtime_chonkcpp_gpu_index` on multi-GPU guests. The new launcher
  interprets numeric IDs in PCI bus order. The deployment probe and optional
  systemd CUDA check use that order too. A previous index can select a
  different card if CUDA previously enumerated the fastest device first.

## Variables

All names in the table use the `ct_runtime_chonkcpp_` prefix.

| Suffix | Default | Purpose |
|---|---|---|
| `instances`, `models` | null, `{}` | Optional desired workers and shared model declarations. |
| `model_family` | `nemochonk` | Default launcher family. |
| `load_balancer` | `{enabled: false}` | Optional shared HTTP frontend. |
| `user`, `group`, `home` | `chonkcpp`, `chonkcpp`, `/var/lib/chonkcpp` | Dedicated service account and working directory. |
| `supplementary_groups` | `[]` | Additional existing GPU access groups. |
| `service_name`, `install_dir` | `chonkcpp.service`, `/opt/chonkcpp` | Dedicated systemd unit and root-owned installation. |
| `archive_url` | GitHub CUDA v2.4.2 archive | Can point at an identical LAN copy. The pinned archive SHA-256 still applies. |
| `driver_library_path` | `/usr/local/nvidia/lib64:/usr/local/nvidia/lib` | Driver search path after the bundle's bin directory. |
| `model_mount`, `model_dir` | `/mnt/models`, its `NemoChonk-Nano-95B-A7B-chonk-GGUF` subdirectory | Dedicated mount and model directory at or below it. |
| `model`, `draft` | Q8_0-MXFP4, Q3Kout-Q2Kexp | Each mapping has a GGUF basename in `name`, byte count in `size`, and lowercase `sha256` when verification is enabled. |
| `mirror_url`, `download_timeout` | empty, 600 | HTTP(S) model directory without credentials or query string. Timeout is in seconds per socket operation. |
| `download_models` | true if a mirror URL is set | Allow missing or invalid GGUF files to be fetched from the mirror. |
| `verify_model_hash` | true | Check GGUF SHA-256 at deployment. The runtime archive pin always applies. |
| `nfs_src` | empty | Expected `server:/export`. Enables NFS source, type and access checks. |
| `nfs_mount_in_ct` | false | Provision NFS in the CT. Otherwise use a pre-mounted filesystem or the PVE play. |
| `nfs_read_only`, `nfs_version` | true, `"4.1"` | NFS access mode and protocol for managed mounts. Writes require read-write access. |
| `storage_reserve_gib` | 5 | Additional free space for transfers. |
| `gpu_index`, `vram_tier` | 0, `24GB` | One CT-visible GPU in PCI bus order and card tier (8GB, 10GB, 12GB, 16GB, 24GB, 32GB, 48GB, 96GB). The tier tunes the launcher without enforcing a memory cap. |
| `context`, `parallel` | 524288, 1 | Total context budget and number of slots. Use a single slot for the full 512K trial. |
| `ubatch`, `cache_mib` | 512, 0 | Physical microbatch and MoE expert cache in MiB. Zero enables automatic sizing. |
| `mtp` | false | Enable the separate MTP draft for speculative decoding. |
| `bind_host`, `port` | `127.0.0.1`, 8320 | IPv4 HTTP listener. |
| `served_model_name`, `api_key` | `nemochonk-nano`, empty | OpenAI model ID and optional bearer token. |
| `readiness_retries`, `readiness_delay` | 120, 5 | Model load retries and interval in seconds. |
| `test_generation` | false | Optional chat probe requiring nonempty content. For NemoChonk it sends `chat_template_kwargs.reasoning_effort=low` and allows up to 512 tokens including reasoning. Other families retain the 128-token probe. These settings apply only to this check. |

## Shared host experts (experimental fork)

The [Linux CUDA fork](https://github.com/ktooi/chonk.cpp/blob/8e873c1e9f7c1a8a87aea5ef65d7c2c916e9b9c8/docs/LINUX.md#share-host-experts-across-cuda-replicas)
can share a pinned host allocation among replicas in the same CT. Each
worker keeps its own GPU cache, KV cache and request state. The default
installation still uses the upstream release with sharing off.

Use one dedicated service account and network namespace for mutually
trusted workers. CUDA registration requires writable shared memory.
Keep GGUF files immutable and use one model reference per weight set.
See [ADR-015](../../adr/adr-015-chonkcpp-shared-experts.md).

### Build and deploy

Run the [helper](../../examples/chonkcpp/build-fork.sh) from a checkout of
this collection on the Ansible controller. It fetches the exact fork and
llama.cpp revisions. Use a trusted Linux x86-64 builder with Git and Docker.
Architecture 86 targets RTX 3090. Set `BUILD_JOBS` to change the default of
two parallel jobs. Set `CHONK_BUILDER=native` only with a compatible local
CUDA toolchain on the selected builder.

```bash
out="$HOME/chonk-dist"
# Optional SSH builder. Omit both exports to compile on the controller.
export CHONK_BUILD_HOST=user@builder
export CHONK_BUILD_IDENTITY="$HOME/.ssh/id_ed25519"
bash examples/chonkcpp/build-fork.sh "$out" 86
```

The SSH builder retains the archive in its printed working directory.
The helper verifies the transfer and revision and writes `fork.json` with
the absolute controller path and SHA-256. Treat the builder and these
files as trusted. The role verifies the digest again inside the CT.

The [four-worker settings](../../examples/chonkcpp/shared-experts.yml)
expect a pre-staged, verified Q8_0-MXFP4 GGUF under
`/mnt/models/huggingface.co/V3sr/NemoChonk-Nano-95B-A7B-chonk-GGUF`.
Use the usual mount settings. Each worker has one 524288-token slot.
Make GPUs 0–3 available. Schedule maintenance because the role replaces
the managed worker set and may interrupt active sessions.

```bash
ansible-playbook -i inventory/ playbooks/runtime_chonkcpp.yml --limit ct-chonkcpp \
  -e @examples/chonkcpp/shared-experts.yml -e "@$out/fork.json"
```

The router defaults to loopback on port 8320. For LAN access set
`-e chonkcpp_frontend_host=<CT IPv4>` and restrict network access.
Keep the existing Vault key settings. Without a configured key the
endpoint is unauthenticated. Workers listen on loopback ports 8331–8334.
The role checks the catalog, contexts, slots, in-graph registration
statistics and live memfd identities. The example sends no generation
requests. Use `GET /v1/models` to inspect the public catalog.

Use model ID `nemochonk-nano` for Q8. To serve Q8 and Q6 together,
add `-e @examples/chonkcpp/mixed-experts.yml` **after** the Q8 file.
This replaces the last two workers with `nemochonk-nano-q6`. Both
models use the same endpoint. Send a stable, distinct session ID per
conversation. The example returns `X-Inference-Worker` for observing
placement. See [routing](../ct_runtime_load_balancer/README.md).

### Capacity and rollback

- `ct_runtime_chonkcpp_shared_experts` and per-worker `shared_experts`
  accept `memfd` and `"off"`. Use one GPU per process. Sharing requires
  the fork archive and model hash verification.
- The RAM estimate includes one target per shared reference and
  `ct_runtime_chonkcpp_shared_worker_ram_gib` (default 3) per shared
  worker. Drafts and auxiliary tables are charged per process.
  Allow additional space for page cache and other services. This check
  estimates capacity and does not reserve memory.
- To revert, reapply your previous upstream inventory and worker list
  without the fork variables. Check RAM first. Four independent private
  copies can exceed the guest limit. The installations are separate.

## Verify

Run these checks in the CT when using the default loopback listener without an API key.

```bash
curl -fsS http://127.0.0.1:8320/health
curl -fsS http://127.0.0.1:8320/v1/models
curl -fsS http://127.0.0.1:8320/props | python3 -c 'import json,sys; p=json.load(sys.stdin); print(p["model_path"],p["total_slots"],p["default_generation_settings"]["n_ctx"])'
journalctl -u chonkcpp.service -b --no-pager -n 60
```

Expect the selected GGUF, one slot and a 524288-token window. Test retrieval
near the beginning, middle and end of a long prompt separately. Measure
prefill, decode, RAM and VRAM before adding MTP or other services.
Reapply unchanged to check for unintended transfers or restarts.

## Shared service supervision

Use [`ct_runtime_supervision`](../ct_runtime_supervision/README.md) to configure
CUDA startup checks and the worker health timer. Both features are opt-in.
