#!/usr/bin/env bash
# Build one pinned bundle on the Ansible controller, outside the guest.
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
revision=$(awk '$1 == "ct_runtime_chonkcpp_fork_revision:" {print $2}' \
    "$root/roles/ct_runtime_chonkcpp/vars/main.yml")
[[ $revision =~ ^[0-9a-f]{40}$ ]] || { echo 'Invalid fork revision' >&2; exit 1; }
out=${1:?Usage: build-fork.sh OUTPUT_DIR [CUDA_ARCHS]}
archs=${2:-86}
mkdir -p -- "$out"
out=$(cd -- "$out" && pwd -P)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
git init --quiet "$work"
git -C "$work" fetch --depth=1 --no-tags https://github.com/ktooi/chonk.cpp.git "$revision"
git -C "$work" checkout --quiet --detach FETCH_HEAD
test "$(git -C "$work" rev-parse HEAD)" = "$revision"
cd "$work"
case "${CHONK_BUILDER:-docker}" in
    docker)
        image="chonk-build:${revision:0:12}"
        docker build -t "$image" - < scripts/Containerfile.linux-cuda
        uid="$(id -u):$(id -g)"
        if docker info --format '{{json .SecurityOptions}}' | grep -q 'name=rootless'; then
            # Root in a rootless container maps to the builder's unprivileged host UID.
            uid=0:0
        fi
        docker run --rm --user "$uid" -e HOME=/tmp -e BUILD_JOBS="${BUILD_JOBS:-2}" \
            -v "$work:/src:ro" -v "$out:/dist" --entrypoint bash "$image" \
            scripts/build_shared_experts_bundle.sh /dist "$archs"
        ;;
    native)
        bash scripts/build_shared_experts_bundle.sh "$out" "$archs"
        ;;
    *) echo 'CHONK_BUILDER must be docker or native' >&2; exit 2 ;;
esac
cd "$out"
archive="chonk-$revision-linux-x64-cuda.tar.gz"
sha256sum -c "$archive.sha256"
test "$(tar -xOzf "$archive" "${archive%.tar.gz}/REVISION")" = "$revision"
python3 - "$archive" <<'PY'
import json
import sys
from pathlib import Path

archive = Path(sys.argv[1])
digest = Path(archive.name + ".sha256").read_text().split()[0]
settings = {"ct_runtime_chonkcpp_fork_archive": str(archive.resolve()),
            "ct_runtime_chonkcpp_fork_sha256": digest}
Path("fork.json").write_text(json.dumps(settings, indent=2) + "\n")
print("Ansible extra vars:", Path("fork.json").resolve())
PY
