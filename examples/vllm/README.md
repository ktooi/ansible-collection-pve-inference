# Serve Qwen4 in an NVIDIA CT

Choose one host-vars file for the existing `runtime_vllm.yml` playbook.
The profiles share the `vllm-qwen4.service` name, `/etc/default/vllm-qwen4`,
`/opt/inference/qwen4-venv` and loopback port 8200. Changing profiles
replaces the previous Qwen4 service settings. Existing services such as
Muse keep running and may occupy the GPU memory needed by Qwen4.

| File | Model | Initial target | Context | Input |
|---|---|---|---|---|
| [Shared RTX 3090](qwen4-35b-a3b-rtx3090-shared.yml) | [RadixArk/Qwen4-35B-A3B-NVFP4](https://huggingface.co/RadixArk/Qwen4-35B-A3B-NVFP4) | Trial with four shared RTX 3090 cards, TP 4 | 262,144 | Text |
| [Shared RTX 3090 + NVIDIA override](#nvidia-nvfp4-at-512k) | [nvidia/Qwen4-35B-A3B-NVFP4](https://huggingface.co/nvidia/Qwen4-35B-A3B-NVFP4/tree/00b1f612ea8c24739c2fc38d010d92ce54349e22) | Four RTX 3090 cards with extra free memory, TP 4 | 524,288 | Text |
| [BF16](qwen4-35b-a3b.yml) | [Qwen/Qwen4-35B-A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B) | Trial with four idle RTX 3090 24 GiB cards, TP 4 | 32,768 | Text |
| [FP8](qwen4-35b-a3b-fp8.yml) | [Qwen/Qwen4-35B-A3B-FP8](https://huggingface.co/Qwen/Qwen4-35B-A3B-FP8) | One H100, H200 or datacenter Blackwell GPU | 131,072 | Text and vision |

## Sharing four RTX 3090s

With just under 16 GiB free per GPU, the official BF16 weights alone exceed
the combined free memory. The shared profile uses a third-party checkpoint.
A [two-card report](https://github.com/vllm-project/vllm/issues/71952)
describes [Marlin](https://github.com/vllm-project/vllm/blob/d38ccb1d6155b331419cab05d31ef1028a550087/vllm/model_executor/kernels/linear/nvfp4/marlin.py)
running its 4-bit weights with 16-bit activations on Ampere and the FP8
N-gram table in host RAM. The four-card profile uses a different
vLLM build. Check the CT's RAM limit as well as free VRAM. The exact host
memory requirement and TP 4 inference are unverified.

Before starting, check the least free GPU in the CT.

```sh
nvidia-smi --query-gpu=index,name,memory.total,memory.free --format=csv
free -h
# On cgroup v2, compare the CT limit with current usage in bytes.
cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.current
```

- `ct_runtime_vllm_gpu_memory_utilization: 0.50` targets half of each GPU's
  **total** memory, about 12 GiB per 24 GiB card. Other processes can still
  consume VRAM during startup or inference.
- With `ct_runtime_vllm_qwen4_headroom_mib: 1024`, the role checks for
  roughly 13 GiB free **on each of the four cards** before a cold start.
  It reports any shortfalls without stopping other services. An active
  Qwen4 service skips this check because its own allocations reduce free
  memory. Check manually before switching profiles on a running service.
  Setting the margin to zero disables this check.
- The shared profile requests **256K (262,144 tokens)** for one sequence,
  including the prompt, tool calls and generated output. Chunked prefill
  processes long prompts in batches of up to 2,048 tokens.
- The free VRAM check does not measure KV cache capacity. During startup,
  check the journal for `Maximum concurrency for 262,144 tokens per request`.
  At least `1.00x` is needed for a full-length sequence. If the KV cache
  is too small, free memory on the limiting GPU before increasing
  `ct_runtime_vllm_gpu_memory_utilization`. Keep the per-card margin in mind.
  The profile does not automatically reduce the context length.

## NVIDIA NVFP4 at 512K

Apply the [NVIDIA override](overrides/nvidia-nvfp4-512k.yml) after the current
shared profile. This replaces the checkpoint behind `qwen4` on port 8200.
Both exports use [the same ModelOpt layout](https://github.com/sgl-project/sglang/pull/58546).
The example keeps the BF16 indexer, separate tokenizer and disabled remote
code. NVIDIA's [vLLM test](https://github.com/NVIDIA/Model-Optimizer/pull/3943)
used B200 GPUs. This 3090 configuration is experimental.

1. Check the physical pool on the PVE host with `pvesm status`. Allow
   about 43.7 GiB for the pinned snapshot plus temporary files, caches
   and other guests' writes. Retain the old checkpoint for rollback.
2. For a cold-start check, stop only `vllm-qwen4.service` in the CT during
   the switchover. The override targets 65% of each GPU plus the 1 GiB
   margin. A GPU reporting 24,145 MiB needs at least 16,719 MiB free.
3. Run from the collection root on the controller with your inventory.

```sh
shared=examples/vllm/qwen4-35b-a3b-rtx3090-shared.yml
nvidia=examples/vllm/overrides/nvidia-nvfp4-512k.yml
ansible-playbook -i inventory/ playbooks/runtime_vllm.yml --limit ct-vllm \
  -e @"$shared" -e @"$nvidia"
```

For a 256K comparison with the same NVIDIA weights, append
`-e '{"ct_runtime_vllm_gpu_memory_utilization":0.50,"ct_runtime_vllm_max_model_len":262144}'`.
To restore RadixArk at 256K, rerun with just the shared profile and any
original site overrides. The playbook starts the service on either path.

The NVIDIA override pins the Hub weights with `qwen4_model_revision`.
For a mirrored snapshot, pass the absolute CT path last, e.g.
`-e ct_runtime_vllm_model=/srv/models/nvidia/Qwen4-35B-A3B-NVFP4`.
Absolute paths omit `--revision`. The [tokenizer](#tokenizer-for-the-shared-rtx-3090-profile)
has its own independent revision or local path.

The role checks the advertised `root` against the configured Hub ID or path
and verifies the requested length. This catches a stale endpoint serving
RadixArk under the same alias. Check the new startup's KV cache capacity
and run [a chat request](#verify-in-the-ct) before raising OpenCode's
`provider.vllm-qwen4.models.qwen4.limit.context` to `524288`. This budget
includes output. Verify long prompts on the target machine.

## Tokenizer for the shared RTX 3090 profile

The RadixArk checkpoint declares a custom `Qwen4Tokenizer`. On the pinned
nightly, loading it with checkpoint Python disabled can fail with
`Couldn't instantiate the backend tokenizer` even when both `sentencepiece`
and `tiktoken` are installed. The shared profile uses
[Hugging Face's Qwen4 processor](https://huggingface.co/huggingface/Qwen4-35B-A3B-processor/tree/97188f0b9395837c8d11643d09670291a9634dea)
for the tokenizer and chat template. It leaves `--trust-remote-code` off.
Keep `--tokenizer-mode hf` with the separate tokenizer so chat requests use
its template. The reasoning and tool parsers still use `qwen4`.

For an older copy of the shared profile, append these arguments to the
existing `ct_runtime_vllm_extra_args` block and rerun the playbook.

```text
--tokenizer-mode hf
--tokenizer huggingface/Qwen4-35B-A3B-processor
--tokenizer-revision 97188f0b9395837c8d11643d09670291a9634dea
```

To mirror the processor, copy `tokenizer.json`, `tokenizer_config.json`,
`chat_template.jinja` and `processor_config.json` from that revision into
one directory readable by the service account. Review the template before
using it. Keep the weights and processor in separate directories. Apply
these overrides in the copied shared profile or pass them in a second
extra-vars file **after** `-e @profile.yml`. The model ID in an extra-vars
file takes precedence over an inventory path.

```yaml
ct_runtime_vllm_model: /srv/models/Qwen4-35B-A3B-NVFP4
qwen4_tokenizer_dir: /srv/models/Qwen4-35B-A3B-processor
```

`qwen4_tokenizer_dir` is an optional variable in this example. Use an
absolute CT path without spaces. It overrides the tokenizer source and
omits the Hub revision flag. Setting only `ct_runtime_vllm_model` still
leaves the tokenizer on the Hub. Verify a chat request after startup.

## When PyTorch sees only two of four GPUs

The four-card profiles require four CUDA devices in the same CT (TP 4 ×
PP 1). The role checks this before free VRAM. Compare the host's numbered
device nodes with the CT configuration on the **PVE host**. Use the VMID
of the existing vLLM CT.

```sh
pct list
read -r -p "Existing vLLM CT VMID: " VMID
ls -l /dev/nvidia[0-9]*
pct config "$VMID" | grep -E 'nvidia|devices.allow|^dev[0-9]+:'
```

Inside the **CT**, check for a CUDA device mask, per-device mounts and
access errors. This works without `nvidia-smi`.

```sh
/opt/inference/qwen4-venv/bin/python -I - <<'PY'
import errno
import os
import torch

print("CUDA_VISIBLE_DEVICES", repr(os.getenv("CUDA_VISIBLE_DEVICES")))
with open("/proc/self/mountinfo") as source:
    mounts = {line.split()[4] for line in source}
for i in range(4):
    node = f"/dev/nvidia{i}"
    try:
        os.close(os.open(node, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK))
        status = "OK"
    except OSError as exc:
        status = errno.errorcode.get(exc.errno, exc.errno)
    print(node, status, "mountpoint=", node in mounts)
print("PyTorch GPU count", torch.cuda.device_count())
PY
```

Device nodes can be present with mode `0666` while the LXC device cgroup
still denies access. When PyTorch reports too few GPUs, the role now opens
and closes each numbered GPU node and reports errors such as `nvidia2=EPERM`.
With the collection's per-device binds, `EPERM` and `mountpoint=False` for
GPUs 2 and 3 warrant checking **both** the `lxc.mount.entry` and
`lxc.cgroup2.devices.allow` entries on the PVE host. For devices 195:2 and
195:3, look for those specific major/minor pairs. Changing file modes
cannot grant cgroup access.

If only GPUs 0 and 1 are configured, check the existing CT definition used by
`playbooks/ct_create.yml`. Automatic NVIDIA passthrough defaults to those
two devices. For a host with four intended devices numbered 0 through 3,
include the following in the **PVE-side CT definition**.

```yaml
ct_instance_enable_nvidia_passthrough: true
ct_instance_nvidia_gpus: [0, 1, 2, 3]
```

A non-empty `ct_instance_nvidia_passthrough_block` overrides automatic
selection. Review any custom mounts and permissions before changing it.
Reapply the [CT definition](../../roles/ct_instance/README.md#select-or-share-nvidia-gpus)
on the correct PVE node with the original VMID and other CT settings.
**Changing the managed block stops and starts the CT by default.** Schedule
the interruption, confirm PyTorch sees four devices, then rerun
`runtime_vllm.yml` against the CT.

If the saved definition already includes all four GPUs, compare it to the
running CT. The role skips the restart when its block is unchanged. Apply
pending mount changes with a scheduled CT shutdown and start. If all four
devices open, check `CUDA_VISIBLE_DEVICES` in the task environment and
driver access. The optional `ct_instance_nvidia_bind_nvidia_smi: true`
exposes the host utility in a CT using host driver libraries. It does
not grant GPU access. Reducing TP to
two halves the aggregate memory budget at the same utilization and may
leave too little KV cache for 256K.

## Before deployment

- Use a CUDA-ready CT in `ct_targets` with Python 3.11–3.14, a host driver
  compatible with CUDA 13.2 and a working CUDA toolkit including `nvcc`.
  Check `nvidia-smi`, `free -h` and `df -h /dev/shm /opt` inside the CT.
  For tensor parallelism, expose all selected GPUs and provide shared memory
  for interprocess communication.
- The [upstream recipe](https://github.com/vllm-project/vllm/blob/main/recipes/models/Qwen/Qwen4-35B-A3B.yaml)
  estimates **72.7 GB of GPU weights and 41 GB of host RAM** for BF16,
  or **39.7 GB and 20.5 GB** for FP8. Host RAM holds the N-gram table.
  Allow additional memory for the runtime and cache, and disk space for the
  whole checkpoint, Python environment and build caches. Weights can be
  unevenly distributed across GPUs.
- Check the storage backing both the CT root and the model cache on the PVE
  host before downloading weights. With LVM-thin, check the pool's data and
  metadata usage. Guest `df` cannot show how many physical blocks other guests
  have consumed. Allow room for partial downloads and concurrent writes.
- The four-card configurations are experimental starting points. The
  [QSA indexer](https://github.com/vllm-project/vllm/blob/d38ccb1d6155b331419cab05d31ef1028a550087/vllm/models/qwen4_exp/nvidia/qsa_indexer.py)
  requires SM89 or newer for FP8. The RTX 3090 is SM86, so both profiles
  use a BF16 indexer, eager execution, one sequence and no MTP.
  GPU deployment and long-context generation remain unverified.
- Only the two official Qwen profiles pass `--trust-remote-code` as in the
  upstream recipe. This allows Python code from the checkpoint to run as
  the service account.
  Use a reviewed source. To pin a Hub snapshot, append `--revision` and
  `--code-revision` with the reviewed model and code commit hashes to
  `ct_runtime_vllm_extra_args`, keeping the existing options. Alternatively,
  point `ct_runtime_vllm_model` at a complete, reviewed local snapshot.

## Deploy

Run from the collection root on the controller. Substitute your inventory
and CT name. Keep any host-specific CUDA mount settings in inventory. Pass
the Qwen4 profile after any other extra-vars files that pin packages.

```sh
profile=examples/vllm/qwen4-35b-a3b-rtx3090-shared.yml
ansible-playbook -i inventory/ playbooks/runtime_vllm.yml \
  --limit ct-qwen4 -e @"$profile"
```

The nightly selects vLLM and its matching PyTorch build together. All
three profiles clear `ct_runtime_vllm_version` and `ct_runtime_vllm_torch_package`
for this run so stable package pins in inventory can stay in place.
If you copied an older profile, add these lines or replace its existing pins.

```yaml
ct_runtime_vllm_version: ""
ct_runtime_vllm_torch_package: ""
```

For a one-time retry, append
`-e '{"ct_runtime_vllm_version":"","ct_runtime_vllm_torch_package":""}'`
to the same command. Use quoted empty strings in YAML. A key with no value
sets it to null and fails the nightly check.

For a model already mirrored to the CT, use the matching checkpoint, e.g.
`-e ct_runtime_vllm_model=/srv/models/Qwen4-35B-A3B-NVFP4` for the shared
profile. See [the separate tokenizer settings](#tokenizer-for-the-shared-rtx-3090-profile)
to mirror its processor too. The service user needs read access to the
weights and configuration. Include the tokenizer, processor files and
required code for the two official profiles. Expand Git LFS pointers first.
The API model ID stays `qwen4`. To persist the profile, put the chosen vars
in the CT's host vars and omit `-e @"$profile"` on future runs.

vLLM 0.35.0 lacks the Qwen4 MoE registration and parsers. The examples use
[an upstream commit](https://github.com/vllm-project/vllm/commit/d38ccb1d6155b331419cab05d31ef1028a550087)
with both. The role resolves the exact CUDA 13.2 version from the official
[per-commit wheel index](https://docs.vllm.ai/en/latest/getting_started/installation/gpu/)
and installs it with uv. The CT needs access to PyPI, the PyTorch CUDA
index and `wheels.vllm.ai` even if the checkpoint is local. If the wheel
manifest is unavailable, check access and select a published Qwen4-capable
commit. For a compatible stable release, clear `ct_runtime_vllm_nightly_commit`
and set `ct_runtime_vllm_version` to that release instead.

## Verify in the CT

The playbook waits for health and checks the served ID. The shared profile
also requires `qwen4` to report `max_model_len` of at least the requested
length (262,144 by default, 524,288 with the NVIDIA override) in
`/v1/models`. This verifies the advertised limit. A full-length generation
still needs to be tested on the target GPUs. Initial model download and kernel
compilation can take several minutes. Run a short generation after startup.

```sh
journalctl -u vllm-qwen4.service -n 100 --no-pager
journalctl -u vllm-qwen4.service -b --no-pager | grep -E 'KV cache size|Maximum concurrency'
curl -fsS http://127.0.0.1:8200/v1/models
curl -fsS http://127.0.0.1:8200/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen4","messages":[{"role":"user","content":"Reply with hello."}],"chat_template_kwargs":{"reasoning_effort":"off"},"max_tokens":64}'
```

For remote clients, tunnel the port with
`ssh -N -L 18200:127.0.0.1:8200 ct-qwen4` and use
`http://127.0.0.1:18200/v1` as the OpenAI base URL.

### OpenCode v1

[opencode-v1.json](opencode-v1.json) targets the shared RTX 3090 profile
through the SSH tunnel above. Copy it to `opencode.json` in the project
root or `~/.config/opencode/opencode.json` on the client. If you already
have a configuration, merge the `vllm-qwen4` entry into `provider` and set
`model` and `small_model` to `vllm-qwen4/qwen4` to use it for both roles.
The placeholder `EMPTY` assumes the default vLLM service without API key
authentication. For an authenticated service, set `apiKey` to
`{env:VLLM_API_KEY}` and export the key on the client.

The model accepts text and tools. The example uses a 262,144-token
context with up to 16,384 output tokens per request. Match the context
to the limit reported by `/v1/models` if you change profiles. Reasoning
defaults to `off`. Use `--variant off`, `low`, `high` or `xhigh` to select it.

If you see `Unexpected reasoning effort none`, replace the `options` and
`variants` blocks under `provider.vllm-qwen4.models.qwen4` with those in
the example. Remove stale `reasoningEffort` entries in both project and
user settings for this model. Keep the provider URL and credentials.
The pinned vLLM API excludes `off` from its top-level `reasoning_effort`
values, while the HF template rejects `none`. The example sets
`chat_template_kwargs.reasoning_effort` directly. A top-level effort
would override it. Start a new OpenCode session after updating the client.

```sh
curl -fsS http://127.0.0.1:18200/v1/models
opencode models vllm-qwen4
opencode run --model vllm-qwen4/qwen4 --agent plan --variant off 'Reply with hello.'
```

## Read-only filesystem during startup

If a retry fails to upload `AnsiballZ_uri.py` with `Read-only file system`,
that attempt never reached `/health`. Pause deployment. In the CT, stop the
Qwen4 service to suspend downloads and automatic restarts while investigating.

```sh
systemctl stop vllm-qwen4.service
systemctl show vllm-qwen4.service -p ActiveState -p SubState
findmnt -T /root/.ansible/tmp -o TARGET,SOURCE,FSTYPE,OPTIONS
findmnt -T /opt/inference -o TARGET,SOURCE,FSTYPE,OPTIONS
```

Use the failing temporary path and the service's actual cache directory if
different. Check the PVE host's backing storage and kernel log using the
[CT storage recovery guide](../../docs/troubleshooting-ct-storage.md).
Ext4 can report both `rw` and `emergency_ro`. Confirm filesystem health,
available capacity and normal writes before rerunning `runtime_vllm.yml`,
which starts the service again.

When checking a stopped, unmounted ext4 CT after restoring pool space,
`pct fsck` runs with automatic repair. If it reports that **fsck** exited
with code 1, ext4 corrected errors. Review the output and repeat the
offline check once to confirm exit code 0. Investigate persistent errors
before mounting the filesystem.

Stopping a unit leaves it enabled at boot. If model downloads must stay
paused across recovery, disable the unit before the first CT boot. After
backing up the data, restoring storage capacity and checking the offline
filesystem, use `pct mount VMID` on the PVE host while the CT is stopped.
Check the printed mount path. For the default path, run the following
with `VMID` set to the recovered CT number.

```sh
root="/var/lib/lxc/${VMID:?set VMID first}/rootfs"
mountpoint -q "$root" && systemctl --root="$root" disable vllm-qwen4.service
systemctl --root="$root" is-enabled vllm-qwen4.service
pct unmount "$VMID"
```

Expect `disabled` (a nonzero exit status). Confirm the unmount succeeded
before starting the CT. The playbook re-enables the unit on deployment.

### Check a Hub cache after I/O errors

Filesystem repair cannot verify the contents of a model shard. After
recovering the CT, run these checks as the service user with the same
Hub cache and credentials. Set `REVISION` to the full commit of the
affected snapshot. Both commands request Hub metadata and leave model
downloads paused.

```sh
hf=/opt/inference/qwen4-venv/bin/hf
repo=RadixArk/Qwen4-35B-A3B-NVFP4
"$hf" cache verify "$repo" --revision "${REVISION:?set REVISION first}" --fail-on-missing-files
"$hf" download "$repo" --revision "$REVISION" --include '*.safetensors' --dry-run
```

Check mismatches separately from files vLLM never requested, such as a
README. A dry run can count a damaged shard as cached. Budget space for
replacements as well as missing files. Hub clients can share blobs across
repositories. Avoid deleting a shared blob by hand.
