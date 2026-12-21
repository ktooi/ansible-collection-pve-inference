# Serve Glimmer 1.5 INT4 vision from a local clone

The [upstream repository](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-ExecuTorch)
contains multiple exports. These instructions use
[cuda-int4-text-vision at a fixed revision](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-ExecuTorch/tree/e290bb1556dce9ffc4d90b19ee819ea3b5ad89f9/cuda-int4-text-vision).
Use a CUDA-ready SM80+ CT and follow the publisher's license and access terms.

## Prepare the files on a connected machine

Run from the collection root with Git, Git LFS and Python 3. Budget space for
both Git LFS objects and the working copy, plus the CT copy and any partial
Hub cache. This fetches only the three required LFS objects.

```sh
set -eu
repo="$HOME/Muse-Glimmer-1.5-30B-ExecuTorch"
rev=e290bb1556dce9ffc4d90b19ee819ea3b5ad89f9
git clone --no-checkout https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-ExecuTorch "$repo"
git -C "$repo" lfs install --local
GIT_LFS_SKIP_SMUDGE=1 git -C "$repo" checkout --detach "$rev"
git -C "$repo" lfs pull --include='cuda-int4-text-vision/model.pte,cuda-int4-text-vision/aoti_cuda_blob.ptd,cuda-int4-text-vision/pos_embed.bin' --exclude='' origin
python3 examples/muse-inference/verify-glimmer-vision.py "$repo" > "$HOME/glimmer-pins.json"
```

For an existing clone, check its revision and run the verifier after fetching
the LFS objects. It reads the original Git LFS pointers from the checked-out
commit and compares each file's length and SHA-256 with the pointer. Keep
the generated revision and digests on the Ansible controller. Transfer this
small JSON file through a trusted channel if the mirror is on another host.

The deployment example uses `-e @"$HOME/glimmer-pins.json"` to load
`muse_mirror_revision` and `muse_mirror_sha256`. Omit that argument if you
already set both variables in inventory, for example in
`host_vars/ct-meta-inference.yml`. Ansible reads each `-e @file` on the
controller before connecting to the CT. A missing file can produce inventory
parser warnings even with a valid inventory.

## Download from a static HTTP(S) server

Publish only the `cuda-int4-text-vision` directory on a trusted LAN. Protect
the files with appropriate access controls. Keep `.git` and credentials
outside the document root. For temporary testing, replace `192.0.2.10` with
the serving host's LAN IP and restrict port 8080 to the intended CT.

```sh
python3 -m http.server 8080 --bind 192.0.2.10 --directory "$repo/cuda-int4-text-vision"
```

From the controller in another terminal, append the following options to your
existing Muse playbook command. Here the example runs from the collection root.
Use the CT-reachable **directory URL**. Trailing slashes are removed before
appending each filename. Check for unintended double slashes within the path.
For an internal repository manager, choose the raw files endpoint that
returns actual bytes.
Set `muse_mirror_url` in the CT's host variables or pass it as the last
extra variable below. Replace the documentation IP with the mirror's address.

```sh
ansible-playbook -i inventory.ini playbooks/runtime_muse_inference.yml --limit ct-meta-inference \
  -e @examples/muse-inference/glimmer-vision-mirror.yml \
  -e @"$HOME/glimmer-pins.json" \
  -e muse_mirror_url=http://192.0.2.10:8080
```

The [Vars file](glimmer-vision-mirror.yml) maps `model.pte`,
`aoti_cuda_blob.ptd` and `pos_embed.bin` to a revision-specific directory under
`/srv/models/glimmer_1_5` on the CT. It clears the catalog variant, configures
the local CUDA program with DFlash and checks all three digests. The CT skips
`muse-inference pull`. A plain Git clone or static server does not implement
the Hugging Face API, so leave `HF_ENDPOINT` alone. APT and pip still need
their own package sources.

Keep both Vars files in the deployment or merge their contents into the CT's
host variables, replacing the existing variant. A later run without the mirror
settings can select the Hub again. Matching local checksums skip downloads.
For new model revisions, verify the new checkout and refresh the pins.

### Diagnose mirror failures

Run this on the **CT** using the same base URL as Ansible. The example server
above serves files directly at its root. Add a variant subdirectory to the
URL only if the server publishes the parent directory.

```sh
base=http://192.0.2.10:8080
for file in model.pte aoti_cuda_blob.ptd pos_embed.bin; do
  curl -sSI --max-time 15 -o /dev/null -w "$file HTTP %{http_code}\n" "$base/$file"
done
```

To check GET from the CT, run [check-mirror.yml](check-mirror.yml) on the
**controller** with your inventory, limit and directory URL. This diagnostic
can check all three Glimmer vision files before you generate the pins.
From the collection root, replace the example address with your mirror.

```sh
ansible-playbook -i inventory.ini examples/muse-inference/check-mirror.yml --limit ct-meta-inference \
  -e muse_mirror_url=http://192.0.2.10:8080
```

If `ct_runtime_muse_inference_artifacts` is already set to a nonempty list,
the probe uses those URLs and headers. To test a deployment that needs
custom headers or paths, pass its usual Vars and pins. The deployment
still requires a trusted SHA-256 for every managed file.

The probe runs on the CT with privilege escalation and the configured proxy,
TLS, resolver and header settings. It reports each GET status and advertised
size, flags HTML or empty responses and hides URLs and headers. It closes
successful binary streams without saving weights. The mirror may log a client
disconnect. A 200 response alone cannot verify the full transfer or SHA-256.
Keep `ct_model_artifacts_no_log` enabled for the deployment.

- **404** — check the document root, path, filename case and effective
  `muse_mirror_url`. Earlier example files assigned a sample address that
  could override host variables when loaded with `-e @...`.
- **401 or 403** — check read access, authentication and proxy policy.
- **000 or connection errors** — check the bind address, TCP port and firewall
  between the CT and mirror. The CT's loopback address points to itself.
- **Proxy errors** — if direct LAN access is intended, repeat the GET check
  with `-e '{"ct_model_artifacts_use_proxy":false}'`. If that works, set
  `ct_model_artifacts_use_proxy: false` for this CT. This affects all files
  in the managed artifact list.
- **Checksum verification failed** — verify the published bytes, revision
  and Git LFS checkout. Check whether the server returned an HTML login page.

## Use a checkout already mounted on the CT

If the verified checkout is readable at `/mnt/models/glimmer` inside the CT,
use these host variables instead. No HTTP server is needed.

```yaml
ct_runtime_muse_inference_model: glimmer_1_5
ct_runtime_muse_inference_variant: ""
ct_runtime_muse_inference_local_model: /mnt/models/glimmer/cuda-int4-text-vision/model.pte
ct_runtime_muse_inference_local_vision: true
ct_runtime_muse_inference_artifacts: []
ct_runtime_muse_inference_dflash: true
ct_runtime_muse_inference_dflash_n_draft: 15
```

Use a read-only mount with directory traversal and file read permissions for
the Muse user. The role checks file headers and availability here. Verify
digests on the source host and restart the service when replacing unmanaged
files at unchanged paths.
