# Serve Qwen4 in an NVIDIA CT

Choose one host-vars file for the existing `runtime_vllm.yml` playbook.
The profiles share the `vllm-qwen4.service` name, `/etc/default/vllm-qwen4`,
`/opt/inference/qwen4-venv` and loopback port 8200. Applying the other
profile replaces the first. Existing services such as Muse keep running
and may occupy the GPU memory needed by Qwen4.

| File | Model | Initial target | Context | Input |
|---|---|---|---|---|
| [BF16](qwen4-35b-a3b.yml) | [Qwen/Qwen4-35B-A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B) | Trial with four RTX 3090 24 GiB cards, TP 4 | 32,768 | Text |
| [FP8](qwen4-35b-a3b-fp8.yml) | [Qwen/Qwen4-35B-A3B-FP8](https://huggingface.co/Qwen/Qwen4-35B-A3B-FP8) | One H100, H200 or datacenter Blackwell GPU | 131,072 | Text and vision |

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
- The four-card configuration is an experimental starting point. The
  [QSA indexer](https://github.com/vllm-project/vllm/blob/d38ccb1d6155b331419cab05d31ef1028a550087/vllm/models/qwen4_exp/nvidia/qsa_indexer.py)
  requires SM89 or newer for FP8. The RTX 3090 is SM86, so the BF16 profile
  explicitly uses the BF16 indexer, eager execution, one sequence and no MTP.
  Increase `ct_runtime_vllm_max_model_len` to `131072` only after checking
  the available KV cache. GPU deployment and generation remain unverified.
- Both profiles pass `--trust-remote-code` as in the upstream recipe. This
  allows Python code from the checkpoint to run as the service account.
  Use a reviewed source. To pin a Hub snapshot, append `--revision` and
  `--code-revision` with the reviewed model and code commit hashes to
  `ct_runtime_vllm_extra_args`, keeping the existing options. Alternatively,
  point `ct_runtime_vllm_model` at a complete, reviewed local snapshot.

## Deploy

Run from the collection root on the controller. Substitute your inventory
and CT name. Keep any host-specific CUDA mount settings in inventory.

```sh
profile=examples/vllm/qwen4-35b-a3b.yml
ansible-playbook -i inventory/ playbooks/runtime_vllm.yml \
  --limit ct-qwen4 -e @"$profile"
```

For a model already mirrored to the CT, append
`-e ct_runtime_vllm_model=/srv/models/Qwen4-35B-A3B`. The directory must be
readable by the service user and include the actual weights, configuration,
tokenizer, processor files and required code. Expand Git LFS pointers first.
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

The playbook waits for health and checks the served ID. Initial model download
and kernel compilation can take several minutes. Inspect the journal while
waiting. Run a short generation after the model loads.

```sh
journalctl -u vllm-qwen4.service -n 100 --no-pager
curl -fsS http://127.0.0.1:8200/v1/models
curl -fsS http://127.0.0.1:8200/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen4","messages":[{"role":"user","content":"Reply with hello."}],"reasoning_effort":"none","max_tokens":64}'
```

For remote clients, tunnel the port with
`ssh -N -L 18200:127.0.0.1:8200 ct-qwen4` and use
`http://127.0.0.1:18200/v1` as the OpenAI base URL.
