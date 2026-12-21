#!/usr/bin/env bash
# Initial deployment with the role's default CT paths and service account.
set -euo pipefail
if [[ $# != 1 || -z $1 || $1 == -* ]]; then
    echo "Usage: bash $0 user@ct-host" >&2
    exit 2
fi

umask 077
stage="$HOME/.cache/muse-glimmer-vision-stage"
mkdir -p "$stage"
export HF_HOME="$stage/huggingface" XDG_DATA_HOME="$stage/.local/share"
export HF_HUB_CACHE="$HF_HOME/hub" HF_HUB_DISABLE_XET=1
export HF_HUB_DOWNLOAD_TIMEOUT=120 HF_HUB_ETAG_TIMEOUT=60
unset MUSE_INFERENCE_CATALOG
muse-inference pull glimmer_1_5 --variant cuda-int4-text-vision

# Preserve relative snapshot links and Muse's verification records. Never copy
# login credentials or default-model, which contains the source machine's path.
cd "$stage"
repo=huggingface/hub/models--meta-models--Muse-Glimmer-1.5-30B-ExecuTorch
tar --exclude='*.incomplete' -cf - "$repo/blobs" "$repo/snapshots" \
    .local/share/muse-inference/verified-exports "$repo/refs/main" |
    ssh -T -- "$1" 'sudo -n -u muse-inference tar --no-overwrite-dir -C /var/lib/muse-inference -xf -'
