# ct_runtime_merlin

Serve [Mistral NemoChonk Nano 95B-A7B Preview](https://huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview/tree/734979ee6f2e51b194a223139ce58b00f7a6dde2)
from the official MXFP4 safetensors with [Merlin Engine 3.0.3.3](https://github.com/halt95/merlin-engine/releases/tag/merlin-v3.0.3.3).
One systemd service shares a sharded model across four RTX 3090 cards. The
[upstream profile](https://github.com/halt95/merlin-engine/blob/merlin-v3.0.3.3/models/nemochonk/README.md)
uses TP2 × PP2, expert parallelism, DCP2, Marlin W4A16 experts, an 8-bit
dense trunk, FP8 KV and MTP with three draft tokens. Multiple chat clients
can share the endpoint. Each request carries its own history.

## Prepare the CT

- Use a Debian 13 x86_64 systemd guest with Python 3.13, working CUDA 13
  driver libraries (R580 or newer), UVM and `nvidia-smi`. Reserve all four
  24 GiB cards. Check `nvidia-smi` on the PVE host for competing workloads.
  If Merlin is stopped, deployment refuses GPUs reporting more than 1 GiB in
  use or unknown use. This is a point-in-time check. Reserve the devices across
  reboots as well. The role leaves guests, drivers and CT devices unchanged.
- Plan for 64 GiB guest RAM initially, at least 1 GiB free in `/dev/shm`
  and writable executable storage for JIT caches. Check the actual peak at
  load time. The first install requires 16 GiB free under `/opt/merlin` by
  default, plus space for OS packages and caches. Check the PVE thin pool
  separately. The CT cannot infer physical free space from its filesystem.
- Review the [model licence](https://huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview/blob/734979ee6f2e51b194a223139ce58b00f7a6dde2/LICENSE.md)
  before obtaining or serving the model. Keep licence notices with the
  snapshot. Stage the four consolidated shards, index, `params.json` and
  `tekken.json` (about 59 GiB total) as regular files in one real directory.
  Use a trusted, separate filesystem and grant the service read access.
  See the [runtime manifest](files/nemochonk.json) and
  [upstream checksums](https://github.com/halt95/merlin-engine/blob/merlin-v3.0.3.3/models/nemochonk/checkpoint.sha256).
- Make package repositories, GitHub releases and the Python package index
  reachable during installation. Ansible needs root access in the CT and
  permission to run tasks as the two service accounts.

## Deploy

Copy the [512K example](../../examples/merlin/nemochonk-nano-512k.yml)
outside the collection, edit the export and add the CT to `ct_targets`.
Run from the collection directory with the collection on the search path.

```bash
ansible-playbook -i inventory/ playbooks/runtime_merlin.yml --limit my-merlin-ct -e @merlin.yml --check
ansible-playbook -i inventory/ playbooks/runtime_merlin.yml --limit my-merlin-ct -e @merlin.yml
```

Check mode validates declarations. Deployment uses the common runtime account
and PAM tasks, probes CUDA as `merlin`, checks the snapshot, installs the
engine and enables `merlin.service`. Readiness checks wait for `/health`,
verify the alias and context at `/v1/models` and check for a 401 without
credentials when a key is set. The example also requires a nonempty answer
from `/v1/chat/completions` with a 512-token generation budget.

### FlashInfer CUDA driver link

The default CT device bindings expose the driver as `libcuda.so.1`. FlashInfer
invokes `c++ -lcuda` to build CUDA extensions at runtime. The role supplies
a private GNU ld input script named `libcuda.so` that resolves this request
to `libcuda.so.1`. Only the compiler search path (`LIBRARY_PATH`) includes
`/etc/merlin/cuda-link`. The dynamic loader path (`LD_LIBRARY_PATH`) stays
unchanged. No system library links or driver packages are required for this fix.

Before the model file checks and on every service start, the `merlin` account
links a tiny program referencing `cuInit` and discards the output without
running it. If this fails, check the driver mount, permissions and compiler
diagnostics. For drivers outside the system search path, include their
directory in `ct_runtime_merlin_ld_library_path`. A successful `nvidia-smi`
alone does not test the linker.

## Variables

See [defaults](defaults/main.yml). Each suffix below has the prefix `ct_runtime_merlin_`.

| Suffix | Default | Meaning |
| --- | --- | --- |
| `gpu_ids` | `[0, 1, 2, 3]` | Four distinct visible CUDA ordinals in PCI bus order |
| `p2p` | `false` | Select the no-P2P profile. Opt in only after verifying peer access for all pairs and adequate BAR1 |
| `context` | `524288` | Per-request input plus output ceiling, 4096–1048576 |
| `max_num_seqs` | `4` | Concurrent sequences in one scheduler, 1–8 |
| `chunk` | `4096` | Prefill token budget, at most 4096 |
| `served_model_name` | `nemochonk-nano` | OpenAI model ID |
| `bind_host`, `port` | `127.0.0.1`, `8340` | IPv4 listener |
| `api_key` | empty | Required outside 127.0.0.1. Supply via Vault |
| `test_generation` | `false` | Send one short chat request during deployment |
| `readiness_retries`, `readiness_delay` | 240, 5 | Health retries and delay in seconds |
| `supplementary_groups` | `[]` | Existing guest GPU groups to append to the service account |
| `install_free_gib` | 16 | Minimum free space for first install |
| `install_dns` | `system` | Inherit resolver settings, or set `tcp` or `single-request-reopen` for installation only |
| `uv_concurrent_downloads` | 2 | Maximum simultaneous uv downloads during installation |
| `uv_http_timeout` | 600 | HTTP read timeout for uv in seconds |
| `recover_incomplete_venv` | `false` | On an explicit retry, preserve a partial uv environment and create a fresh one |
| `model_mount`, `model_dir` | `/mnt/models`, snapshot under `huggingface.co/mistralai/` | Dedicated mount and full model directory |
| `verify_model_hash` | `true` | Read and hash existing files on deployment. Disabling skips the full read and retains size and access checks |
| `download_models`, `mirror_url` | `false`, empty | Optional local repair from a mirror directory URL containing all seven files |
| `storage_reserve_gib` | 5 | Space to keep free after pending downloads |

The [common NFS mapping](../../examples/model-nfs/README.md) defaults to a
pre-attached read-only PVE bind. Use `mount_in_ct: true` only in a guest
permitted to mount NFS. The service checks the declared export, mode,
file sizes and readability at startup. No weights are written to NFS.
For local storage omit `ct_model_nfs` and mount a dedicated filesystem.
Downloads require writable ext4, XFS, Btrfs or ZFS and a direct HTTP(S)
mirror. Every new download is checksum-verified. Keep parent directories
administrator-controlled. Prefer HTTPS.

## Operation and security

Keep the listener on loopback. For remote clients use an SSH tunnel or an
authenticated TLS proxy with a narrow route allowlist and request limits.
Restrict access to the CT, including distributed worker ports. The API key
protects a subset of routes including the OpenAI endpoints. Other paths such as `/invocations` may bypass it.
The service uses a root-only environment file for the key, opts out of usage
reporting, uses local model files and restricts remote media domains.
See [upstream security guidance](https://github.com/halt95/merlin-engine/blob/merlin-v3.0.3.3/SECURITY.md).

The unprivileged `merlin-build` account installs a versioned checkout with
the pinned release wheel, uv and hash-locked dependencies. The `merlin`
account reads the installation and writes caches under `/var/lib/merlin`.
Each run checks the commit, tracked changes and upstream install receipts.
The initial Git checkout and each GitHub release download can retry twice,
five seconds apart. Commit and checksum mismatches still fail the deployment.
For persistent connection errors, check HTTPS from the CT as `merlin-build`.
Installation uses `github.com`, its release asset redirects, `pypi.org` and
`files.pythonhosted.org` even when all model files are on NFS.
If UDP DNS times out and the configured resolver supports TCP, try
`-e ct_runtime_merlin_install_dns=tcp`. The alternative `single-request-reopen`
separates A and AAAA queries onto different sockets. Both overrides set
`LOCALDOMAIN` to an empty string and use a two-second resolver timeout with
two attempts. Use fully qualified names for any required proxies. These
settings apply to clients using the system resolver during engine installation.
They leave the CT's DNS files, NFS, model checks and systemd service unchanged.

### Interrupted dependency downloads

After `SOURCE OK` and `WHEEL OK`, a timeout while reading a package body
can leave a virtual environment without an install receipt. The upstream
installer requires a fresh path. Check free space in the CT and on its
backing pool, and confirm that the previous install has exited and the
service is stopped. To retry on a slow link, add this **one-time** option to
the original playbook invocation. Use JSON so the values retain their types.

```bash
-e '{"ct_runtime_merlin_recover_incomplete_venv":true,"ct_runtime_merlin_uv_concurrent_downloads":1}'
```

The installer locks the checkout and moves the partial directory to
`/opt/merlin/.partial-<commit-prefix>-<unique>/venv` before starting again.
It leaves the persistent uv cache intact. Previously cached packages can be
reused and incomplete downloads may start over. The upstream lock and hash
checks still apply. The role never removes the saved copy. Review it after
verifying the service.

The default refuses to replace an existing environment. Recovery requires
an installer-owned uv environment and refuses symlinks, mount points, build
receipts and installed launchers. Existing completed installations follow
the normal verification path. Inspect other failures manually.
Treat native binaries and dependencies as trusted code. Check hashes and
review changes again when updating the [release pins](vars/main.yml).

### Runtime supervision

Both [shared probes](../ct_runtime_supervision/README.md) are enabled.
Allow time for JIT compilation on first boot. Inspect
`journalctl -b -u merlin.service` for preflight, GPU KV capacity and load
failures. The watchdog has a 1200-second startup grace period. After fixing a
start-limit failure run `systemctl reset-failed merlin.service` and start it again.
Four simultaneous full-length sessions require at least 2,097,152 tokens
of effective capacity. Verify the reported pool and test increasing prompt
lengths under load. The upstream benchmarks cover shorter concurrent requests.
