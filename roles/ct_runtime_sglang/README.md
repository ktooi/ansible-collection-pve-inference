# Role: ct_runtime_sglang

## Purpose
Install and run SGLang directly inside CT as a systemd-managed service.

Supported CT distributions: Debian 12/13, Ubuntu 22.04/24.04 LTS, and RHEL/AlmaLinux/Rocky/Oracle Linux 9/10.

## Usage
```yaml
- hosts: ct_targets
  become: true
  roles:
    - role: ktooi.pve_inference.ct_runtime_common
    - role: ktooi.pve_inference.ct_runtime_launcher_common
    - role: ktooi.pve_inference.ct_runtime_sglang
```

## Release and migration

The [1.0.1 package](https://github.com/sgl-project/sglang/releases/tag/v1.0.1)
uses `sglang serve`. This pin can change an existing installation. Use a dedicated
virtual environment with Python 3.11 or newer (3.12 recommended), a compatible CUDA driver and
wheels. For an existing unpinned installation, `ct_runtime_sglang_version: ""`
preserves the previous package selection. Other versions retain the legacy
`python -m sglang.launch_server` entry point.

For a compatible Qwen4 model with a separate local tokenizer, set the following
variables and remove equivalent flags from `extra_args`.

```yaml
ct_runtime_sglang_tokenizer_path: /mnt/models/qwen4-tokenizer
ct_runtime_sglang_tool_call_parser: qwen4
ct_runtime_sglang_reasoning_parser: qwen4
```

EAGLE with top-k 1 uses one fewer speculative step than the verification token
budget. The default budget of three yields two steps when MTP is enabled.

## Variables

| Variable | Description | Default | Allowed values |
|---|---|---|---|
| `ct_runtime_sglang_user` | Service user | `infer` | Existing Linux username |
| `ct_runtime_sglang_group` | Service group | `infer` | Existing Linux group |
| `ct_runtime_sglang_venv` | Python virtualenv path | `/opt/inference/venv` | Absolute path |
| `ct_runtime_sglang_workdir` | Working directory | `/opt/inference` | Absolute path |
| `ct_runtime_sglang_env_file` | Environment file path | `/etc/default/sglang` | Absolute path |
| `ct_runtime_sglang_service_name` | systemd unit name | `sglang.service` | Valid unit name |
| `ct_runtime_sglang_bind_host` | API bind host | `{{ ct_runtime_launcher_bind_host | default('0.0.0.0') }}` | IP/host string |
| `ct_runtime_sglang_port` | API port | `{{ ct_runtime_launcher_port | default(8000) }}` | Integer `1..65535` |
| `ct_runtime_sglang_model` | Model identifier/path | `{{ ct_runtime_launcher_model | default('Qwen/Qwen2.5-7B-Instruct', true) }}` | Valid model identifier/path |
| `ct_runtime_sglang_tensor_parallel_size` | Tensor parallel size | `{{ ct_runtime_launcher_tensor_parallel_size | default(1) }}` | Integer `>=1` |
| `ct_runtime_sglang_context_length` | Context length | `{{ ct_runtime_launcher_context_length | default(8192) }}` | Integer `>=1` |
| `ct_runtime_sglang_dtype` | Dtype | `{{ ct_runtime_launcher_dtype | default('auto') }}` | Runtime-supported dtype |
| `ct_runtime_sglang_enable_mtp` | Enable SGLang MTP-style speculative decoding (EAGLE settings for DeepSeek-style MTP) | `false` | `true` / `false` |
| `ct_runtime_sglang_mtp_num_draft_tokens` | Verification token budget for MTP/EAGLE | `3` | Integer `>=2` when enabled |
| `ct_runtime_sglang_extra_args` | Extra launcher args | `{{ ct_runtime_launcher_extra_args | default('') }}` | String |
| `ct_runtime_sglang_version` | SGLang package version | `1.0.1` | Empty or version string |
| `ct_runtime_sglang_tokenizer_path` | Tokenizer path or ID | `""` | Plain path or model ID |
| `ct_runtime_sglang_tool_call_parser` | Tool parser | Shared launcher value or empty | Parser name |
| `ct_runtime_sglang_reasoning_parser` | Reasoning parser | Shared launcher value or empty | Parser name |

## Shared service supervision

Use [`ct_runtime_supervision`](../ct_runtime_supervision/README.md) to configure
CUDA startup checks and the worker health timer. Both features are opt-in.
