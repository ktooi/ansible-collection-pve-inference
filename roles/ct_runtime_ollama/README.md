# Role: ct_runtime_ollama

## Purpose
Install and run Ollama directly inside CT as a systemd-managed service.

Supported CT distributions: Debian 12/13, Ubuntu 22.04/24.04 LTS, and RHEL/AlmaLinux/Rocky/Oracle Linux 9/10.

## Usage
```yaml
- hosts: ct_targets
  become: true
  roles:
    - role: ktooi.pve_inference.ct_runtime_common
    - role: ktooi.pve_inference.ct_runtime_launcher_common
    - role: ktooi.pve_inference.ct_runtime_ollama
```

## Upgrading to the Linux amd64 release

The [v0.40.26 archive](https://github.com/ollama/ollama/releases/tag/v0.40.26)
uses `.tar.zst`. The role installs tar and zstd and verifies the SHA-256 before
extraction. Allow at least 5 GiB for a fresh download and installation, plus
space for models and any existing installation. Check backing storage on thin
volumes. For a mirror with identical bytes, change only the URL. If selecting
another archive, set its trusted SHA-256 and a distinct archive path as well.
The role preserves existing directory permissions and does not remove old
runner files. Use a clean installation prefix for a major upgrade if old
libraries remain.

For a prepopulated read-only [NFS store](../model_nfs/README.md), use a
dedicated Ollama models subdirectory and leave pulls disabled. The role sets
`OLLAMA_NOPRUNE=true` on read-only shares. When pulls are enabled, the CLI
waits for the configured host and port before checking the selected model.

```yaml
ct_runtime_ollama_no_cloud: true
ct_runtime_ollama_context_length: 8192
ct_runtime_ollama_num_parallel: 1
ct_runtime_ollama_flash_attention: true
ct_runtime_ollama_kv_cache_type: q8_0
```

## Flow
```mermaid
flowchart TD
    A[Download Ollama archive] --> B[Extract to /usr/local]
    B --> C[Render env and systemd unit]
    C --> D[Enable/start service]
    D --> E{pull_model?}
    E -->|true| F{model exists?}
    F -->|no| G[ollama pull model]
    F -->|yes| H[skip pull]
    E -->|false| H[done]
```

> MTP note: Ollama currently has no documented native MTP server flag, so this role does not provide an MTP switch.

## Variables

| Variable | Description | Default | Allowed values |
|---|---|---|---|
| `ct_runtime_ollama_user` | Service user | `infer` | Existing Linux username |
| `ct_runtime_ollama_group` | Service group | `infer` | Existing Linux group |
| `ct_runtime_ollama_workdir` | Working directory | `/opt/inference` | Absolute path |
| `ct_runtime_ollama_env_file` | Environment file path | `/etc/default/ollama` | Absolute path |
| `ct_runtime_ollama_service_name` | systemd unit name | `ollama.service` | Valid unit name |
| `ct_runtime_ollama_bind_host` | API bind host | `{{ ct_runtime_launcher_bind_host | default('0.0.0.0') }}` | IP/host string |
| `ct_runtime_ollama_port` | API port | `{{ ct_runtime_launcher_port | default(11434) }}` | Integer `1..65535` |
| `ct_runtime_ollama_model` | Model name to pull (optional) | `{{ ct_runtime_launcher_model | default('', true) }}` | Empty or model name |
| `ct_runtime_ollama_serve_models_path` | Models directory | `/var/lib/ollama` | Absolute path |
| `ct_runtime_ollama_binary_url` | Download URL for Ollama archive | `https://github.com/ollama/ollama/releases/download/v0.40.26/ollama-linux-amd64.tar.zst` | Valid URL |
| `ct_runtime_ollama_binary_archive` | Download destination file | `/var/cache/ollama-v0.40.26-linux-amd64.tar.zst` | Absolute path |
| `ct_runtime_ollama_binary_sha256` | Archive SHA-256 | Release digest in defaults | 64 lowercase hexadecimal characters |
| `ct_runtime_ollama_no_cloud` | Disable cloud features | `false` | Boolean |
| `ct_runtime_ollama_context_length` | Context tokens | `null` | Positive integer or null |
| `ct_runtime_ollama_num_parallel` | Parallel requests | `null` | Nonnegative integer or null, zero selects backend default |
| `ct_runtime_ollama_flash_attention` | Request flash attention | `null` | Boolean or null |
| `ct_runtime_ollama_kv_cache_type` | KV cache type | Empty | `f16`, `q8_0`, `q4_0` or empty. Quantized options require flash attention enabled. |
| `ct_runtime_ollama_binary_dest_dir` | Archive extract destination | `/usr/local` | Absolute path |
| `ct_runtime_ollama_extra_args` | Extra `ollama serve` args | `{{ ct_runtime_launcher_extra_args | default('') }}` | String |
| `ct_runtime_ollama_pull_model` | Pull model after service start | `false` | `true` / `false` |

## Shared service supervision

Use [`ct_runtime_supervision`](../ct_runtime_supervision/README.md) to configure
CUDA startup checks and the worker health timer. Both features are opt-in.
