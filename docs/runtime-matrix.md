# Runtime Support Matrix

| PVE    | Vendor | Runtime | Status      | Notes |
|--------|--------|---------|-------------|-------|
| 9.1.x  | NVIDIA | vLLM    | Supported   | Main production path |
| 8.x    | NVIDIA | vLLM    | Supported   | Compatibility path |
| 9.0.x  | NVIDIA | vLLM    | Best-effort | Validate before production use |
| 9.1.x  | NVIDIA | [Merlin](../roles/ct_runtime_merlin/README.md) | Deployment pending | NemoChonk Nano MXFP4, four-GPU CUDA trial |
| 9.1.x  | NVIDIA | [Strata](../roles/ct_runtime_strata/README.md) | Deployment pending | NemoChonk Nano MXFP4 (1–2 CUDA GPUs) and Qwen4 35B-A3B GGUF (1–4, pinned UD-Q4_K_XL or compatible custom files), 512K trials |
| 9.1.x  | NVIDIA | [Muse Inference](../roles/ct_runtime_muse_inference/README.md) | Deployment pending | Glimmer 1.5/1.0 CUDA wheel, driver supporting CUDA 13.2 |
| 9.1.x  | NVIDIA | [SGLang](../roles/ct_runtime_sglang/README.md) | Planned     | Role available, validation in progress |
| 9.1.x  | NVIDIA | [TGI](../roles/ct_runtime_tgi/README.md) | Planned     | Role available, validation in progress |
| 9.1.x  | NVIDIA | [Ollama](../roles/ct_runtime_ollama/README.md) | Planned     | Role available, validation in progress |
| 9.1.x  | AMD    | vLLM    | Planned     | Future extension |
| 9.2.x  | NVIDIA | stable-diffusion.cpp | Deployment pending | Native role and pinned P-H3 example; proposed RTX 3090 x4 trial |
| 9.1.x  | NVIDIA | [chonk.cpp](../roles/ct_runtime_chonkcpp/README.md) | Deployment pending | CUDA v2.6.0, one GPU per worker, NemoChonk Nano GGUF, 512K trial |

The sd.cpp role has an initial Debian 12/13 and Ubuntu 22.04/24.04 guest package
path. These are implementation targets, not completed GPU deployment results.
PVE 9.2 remains subject to the collection's existing best-effort host policy.
Keep [ADR-006](../adr/adr-006-sdcpp-runtime.md) Proposed until the actual
[deployment acceptance record](sdcpp-deployment.md#acceptance-record) is reviewed.
Syntax/template/local-fixture checks do not establish model inference or LLM
co-residency, and support status from another runtime does not transfer to sd.cpp.

## Runtime releases reviewed on 2026-12-30

| Runtime | Upstream | Deployment impact |
|---|---|---|
| [vLLM Core](../roles/ct_runtime_vllm/README.md) | [0.36.0](https://github.com/vllm-project/vllm/releases/tag/v0.36.0) | Pinned by default, optional per-GPU KV budget and separate tokenizer |
| vLLM-Omni | [0.34.0](https://github.com/vllm-project/vllm-omni/releases/tag/v0.34.0) | Pairs with Core 0.34.0, requires Model Runner V2 |
| SGLang | [1.0.1](https://github.com/sgl-project/sglang/releases/tag/v1.0.1) | Pinned by default, `sglang serve`, separate tokenizer and parsers |
| Ollama | [0.40.26](https://github.com/ollama/ollama/releases/tag/v0.40.26) | SHA-256 verified Linux amd64 tar.zst archive |
| [stable-diffusion.cpp](../roles/ct_runtime_sdcpp/README.md) | [master-1352-400a530](https://github.com/leejet/stable-diffusion.cpp/releases/tag/master-1352-400a530) | Eager startup, idle weight release, pixel limits and updated model status |
| TGI | [3.3.7](https://github.com/huggingface/text-generation-inference/releases/tag/v3.3.7) | Maintenance mode. Supply the native stack separately and verify the launcher. |
| chonk.cpp | [2.6.0](https://github.com/V3sr/chonk.cpp/releases/tag/v2.6.0) | NemoChonk startup fix, optional sparse prefill reuse on local NVMe |
| Strata | [0.2.46](https://github.com/Niko1221/Strata/releases/tag/v0.2.46) | Engine 0.1.98, Qwen4 conversation cache threshold |
| Merlin Engine | [3.0.3.3](https://github.com/halt95/merlin-engine/releases/tag/merlin-v3.0.3.3) | Existing pin retained |
| Muse Inference | [0.1.0rc7](https://pypi.org/project/muse-inference/0.1.0rc7/) | Existing preview pin retained |

### Upstream changes relevant to these deployments

- chonk.cpp adds Ling-3.3-flash and DeepSeek-V4.1-Flash-1214 to its own model
  catalog. The role uses explicit verified files. Its optional NVMe path reuses
  experts within a worker during prefill. It does not share RAM across processes.
- Strata [0.2.45](https://github.com/Niko1221/Strata/releases/tag/v0.2.45)
  optimized Qwen4 and NemoChonk for several GPU and quantization combinations.
  0.2.46 fixes Qwen4 mixed-precision packs and platform-specific regressions.
  Check the exact weight format before comparing upstream throughput.
- sd.cpp improves CUDA INT8 and SageAttention, fixes ControlNet placement for
  Z-Image lite and reports failed LoRA writes. Bundled GGML now builds only the
  F16 KV FlashAttention kernels by default. This does not change weight precision.
- vLLM Core adds Qwen4 MoE and additional ASR models. Omni moves generation to
  Model Runner V2 and adds MiniMax-H3-Image, FLUX.3 Klein and video streaming.
  SGLang adds Qwen4-35B-A3B and Mistral Large 4 support.
- Ollama improves Muse Glimmer tool calls and streaming via the Responses API,
  and accepts prior tool calls with empty arguments in Chat Completions.
  TGI 3.3.7 adds image fetch limits and fixes automatic NVIDIA shard selection.

### Upgrading

Before reapplying a previously unpinned Python role, check the target interpreter,
driver and wheel compatibility. The reviewed Core package requires Python
3.11–3.14, the Omni pair 3.11–3.13 and SGLang at least 3.11. Dependency
resolution was checked with Python 3.12 on Linux x86-64. Use separate virtual
environments. If the guest's `python3` is too old, provision a compatible venv
first and set `ct_runtime_common_venv` and the runtime's `*_venv` to that path.
The common role preserves an existing venv.

To keep the previous unpinned package selection with `present`, set
`ct_runtime_vllm_version: ""` or `ct_runtime_sglang_version: ""` as appropriate.
Explicit package pins remain available. Release selection does not change the
hardware validation status above.
