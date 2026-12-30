# Role: ct_runtime_tgi

## Purpose
Configure a preinstalled Hugging Face Text Generation Inference (TGI) stack
as a systemd service. Upstream is in maintenance mode. This role targets the
[3.3.7 launcher interface](https://github.com/huggingface/text-generation-inference/releases/tag/v3.3.7).

Provision the launcher, router and model server with compatible dependencies
before deploying. The optional PyPI `text-generation` package supplies a client.
The role checks `text-generation-launcher --version` before writing the unit.
If pinning, use the exact version printed by that executable. The v3.3.7 source
tag declares `3.3.6-dev0` in the workspace Cargo manifest.

The service uses `--max-input-tokens` and reserves output space. If your inventory
sets equal input and total limits, reduce the input limit or remove the override.
With `auto` the launcher selects the dtype.

Supported CT distributions: Debian 12/13, Ubuntu 22.04/24.04 LTS, and RHEL/AlmaLinux/Rocky/Oracle Linux 9/10.

## Usage
```yaml
- hosts: ct_targets
  become: true
  roles:
    - role: ktooi.pve_inference.ct_runtime_common
    - role: ktooi.pve_inference.ct_runtime_launcher_common
    - role: ktooi.pve_inference.ct_runtime_tgi
```

> MTP note: TGI exposes speculation methods such as Medusa/ngram, but this role does not expose a dedicated MTP toggle because TGI currently has no documented native `method=mtp` mode. Use `ct_runtime_tgi_extra_args` for non-MTP speculation tuning if needed.

## Variables

| Variable | Description | Default | Allowed values |
|---|---|---|---|
| `ct_runtime_tgi_user` | Service user | `infer` | Existing Linux username |
| `ct_runtime_tgi_group` | Service group | `infer` | Existing Linux group |
| `ct_runtime_tgi_workdir` | Working directory | `/opt/inference` | Absolute path |
| `ct_runtime_tgi_env_file` | Environment file path | `/etc/default/tgi` | Absolute path |
| `ct_runtime_tgi_service_name` | systemd unit name | `tgi.service` | Valid unit name |
| `ct_runtime_tgi_launcher_cmd` | TGI launcher command | `/usr/local/bin/text-generation-launcher` | Executable path |
| `ct_runtime_tgi_packages` | Optional Python dependencies | `[]` | Pip package list |
| `ct_runtime_tgi_version` | Expected native version token | `""` | Empty or exact version string |
| `ct_runtime_tgi_bind_host` | API bind host | `{{ ct_runtime_launcher_bind_host | default('0.0.0.0') }}` | IP/host string |
| `ct_runtime_tgi_port` | API port | `{{ ct_runtime_launcher_port | default(8000) }}` | Integer `1..65535` |
| `ct_runtime_tgi_model` | Model identifier | `{{ ct_runtime_launcher_model | default('mistralai/Mistral-7B-Instruct-v0.3', true) }}` | Valid model identifier |
| `ct_runtime_tgi_dtype` | Dtype | `{{ ct_runtime_launcher_dtype | default('auto') }}` | `auto`, `float16`, `bfloat16` |
| `ct_runtime_tgi_max_input_length` | Max input tokens | 7/8 of total, rounded down | Positive integer below total |
| `ct_runtime_tgi_max_total_tokens` | Max total tokens | `{{ ct_runtime_launcher_context_length | default(8192) }}` | Integer `>=2` |
| `ct_runtime_tgi_max_concurrent_requests` | Max concurrent requests | `{{ ct_runtime_launcher_max_num_seqs | default(32) }}` | Integer `>=1` |
| `ct_runtime_tgi_extra_args` | Extra launcher args | `{{ ct_runtime_launcher_extra_args | default('') }}` | String |

## Shared service supervision

Use [`ct_runtime_supervision`](../ct_runtime_supervision/README.md) to configure
CUDA startup checks and the worker health timer. Both features are opt-in.
