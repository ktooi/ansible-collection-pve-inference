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

The default upstream deployment is unchanged. To evaluate the
[fork](https://github.com/ktooi/chonk.cpp/tree/feat/shared-experts), use
[ADR-015](../../adr/adr-015-chonkcpp-shared-experts.md) and its
[engine test plan](https://github.com/ktooi/chonk.cpp/blob/feat/shared-experts/docs/SHARED_EXPERTS.md).
Replicas share GGUF pages or a pinned RAM copy of the same host experts. Each request runs on one GPU with its own KV state and expert cache.
Different files or models do not share these pages.

### Build and deploy a trial

On an x86-64 Linux controller with Git, Python 3 and Docker, from the collection
root, run the [builder](../../examples/chonkcpp/build-fork.sh). It fetches the
pinned commit, builds the fork's CUDA 12.8 image and produces a local archive
and extra vars. The build needs network access, disk space and time for CUDA
compilation. Check free space under the Docker data root too. The vfs storage
driver may copy the entire toolkit for each layer. The build can run without a GPU. Set `CHONK_BUILDER=native` to use an
existing compatible build toolchain. Use a trusted machine and a fresh output
directory. Keep the archive and generated vars together on that controller.

```bash
out="$HOME/chonk-trial"
bash examples/chonkcpp/build-fork.sh "$out" 86
```

Architecture 86 targets RTX 3090. Review `fork.json` and verify the archive
digest against the build output. The role requires both an absolute
`ct_runtime_chonkcpp_fork_archive` path and `ct_runtime_chonkcpp_fork_sha256`.
It checks the archive before extraction and the revision before launch.
Use only trusted builds. Neither check authenticates a compromised builder.

Use a test host in `ct_targets`, with this collection branch on the Ansible
collection path. Keep your mount and authentication settings. Pre-stage the
default GGUF on the dedicated model filesystem. The
[trial vars](../../examples/chonkcpp/shared-experts.yml) replace the managed
worker set and use loopback listeners. Plan downtime if changing an existing
deployment. Check mode validates declarations only.

To retain an existing LAN endpoint, copy the example and set
`ct_runtime_chonkcpp_load_balancer.bind_host` and its `port` to the intended
frontend. Keep the workers on loopback. Preserve your Vault-backed API key
and TLS proxy or SSH tunnel. An extra-vars file replaces the complete
load balancer mapping, including listener and affinity settings.

```bash
trial=(ansible-playbook -i inventory/ playbooks/runtime_chonkcpp.yml
       --limit ct-chonkcpp -e @examples/chonkcpp/shared-experts.yml -e "@$out/fork.json")
"${trial[@]}" --check
"${trial[@]}" -e chonkcpp_replica_count=1
"${trial[@]}"
# Only after checking the two-worker results and memory headroom
"${trial[@]}" -e chonkcpp_replica_count=4
```

This configures one, two or four 512K single-slot Nano workers on ports 8331
through 8334, with a session router on 127.0.0.1:8320. The generation test
uses short prompts. It does not exercise the full context. Check each
worker's `/chonk_stats` directly. On an unauthenticated loopback trial run
this in the guest while the workers are idle.

```bash
python3 -I - <<'PY'
import http.client, json
for port in (8331, 8332):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", "/chonk_stats")
    print(port, json.load(conn.getresponse())["shared_experts"])
    conn.close()
PY
```

Expect a positive `expert_bytes` and the active replica count for this
mapping (`-1` if counting is unavailable). Inspect `mode`, `registered_bytes`
and `groups_in_graph`. Compare summed GGUF PSS in the server processes'
`/proc/PID/smaps` and cgroup `memory.current` with the one-worker baseline.
RSS double counts shared pages. The savings estimate is group-wide.
For example, as guest root with only the trial replicas running, sum GGUF
PSS in the worker units. Compare the reported total for two and four
replicas after the same warmup.

```bash
for unit in chonkcpp@nano-gpu{0,1,2,3}.service; do
    systemctl is-active --quiet "$unit" || continue
    cg=$(systemctl show -p ControlGroup --value "$unit")
    while read -r pid; do
        awk '/^[0-9a-f]+-[0-9a-f]+ / {gguf = /[.]gguf$/}
             gguf && /^Pss:/ {sum += $2} END {print sum+0}' "/proc/$pid/smaps"
    done < "/sys/fs/cgroup$cg/cgroup.procs"
done | awk '{sum += $1} END {printf "Total GGUF PSS %.2f GiB\n", sum/1048576}'
```

This assumes cgroup v2 and access to each process map.
Measure cold start, decode speed and memory under concurrent requests.
For NFS, use one coherent mount. Never overwrite or truncate a live GGUF.

### Placement and memory policy

- Set `ct_runtime_chonkcpp_shared_experts` globally or `shared_experts` per
  worker. The default is `"off"`. Use `auto` to attempt CUDA registration
  with a shared pageable fallback, `pinned` to require registration or
  `pageable` to skip it. Model hash verification is required for sharing.
- For trusted Linux CUDA replicas that lack read-only registration, pass
  `-e ct_runtime_chonkcpp_shared_experts=memfd` after the example vars.
  Use a dedicated service UID and the same network namespace. Peers can
  write the shared copy, so keep untrusted code under a different UID.
  Every replica must register the entire arena with CUDA and report
  in-graph support for every MoE group. Rebuild the fork archive at the
  pinned revision and update its SHA-256 before deploying. Readiness requires
  the cumulative `shared_experts.memfd_scheduler_bytes` in `/chonk_stats`.
  This tracks generic prefill scheduler uploads from shared memory, including
  padding. Zero is valid when other paths handle all uploads. Check the PSS of
  `/memfd:chonk-experts (deleted)` in each server's smaps. This mode has
  no automatic fallback. It does not need a large /dev/shm mount.
- The RAM estimate counts the target GGUF set once per shared `model_ref`
  and backing type (direct GGUF and memfd are charged separately),
  plus `ct_runtime_chonkcpp_shared_worker_ram_gib` (default 3) per shared
  worker. Drafts and auxiliary tables are charged per process. Private
  workers still pay the original full cost. Four shared Nano replicas
  estimate about 61.7 GiB. Allow additional headroom for the OS, startup
  peaks and driver memory. This estimate cannot guarantee a fit in 64 GiB.
- Set `vram_budget_mib` on **each** worker sharing a CUDA ordinal, or
  `ct_runtime_chonkcpp_vram_budget_mib` for a common value. Keep
  `cache_mib: 0` and a consistent `vram_tier`. The role checks the sum
  against the tier and detected capacity. The fork uses the budget to size
  the MoE cache. CUDA can exceed it. Leave headroom for transient allocations.
  Use separate model references and aliases for different weights. For
  example, with two suitable pre-declared MoE models on a 24 GiB device:

```yaml
ct_runtime_chonkcpp_instances:
  - {name: a0, model_ref: a, gpu_index: 0, port: 8331, context: 8192, vram_budget_mib: 11000}
  - {name: e0, model_ref: e, gpu_index: 0, port: 8332, context: 8192, vram_budget_mib: 11000}
```

To roll back, remove the trial vars and archive settings and reapply a
known-good upstream configuration with enough private RAM and one worker
per GPU. The upstream and fork installation directories are separate.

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
