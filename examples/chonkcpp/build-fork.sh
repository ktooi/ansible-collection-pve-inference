#!/usr/bin/env bash
# Build on the controller or on a trusted SSH builder. No inventory or model data is sent.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
revision=$(awk '$1 == "ct_runtime_chonkcpp_fork_revision:" {print $2}' \
    "$here/../../roles/ct_runtime_chonkcpp/vars/main.yml")
out=${1:?Usage: build-fork.sh OUTPUT_DIR [CUDA_ARCH]}
arch=${2:-86}
jobs=${BUILD_JOBS:-2}
builder=${CHONK_BUILDER:-docker}
host=${CHONK_BUILD_HOST:-}
[[ $revision =~ ^[0-9a-f]{40}$ && $arch =~ ^[0-9]+a?$ && $jobs =~ ^[1-9][0-9]*$ ]]
[[ $builder == docker || $builder == native ]]
mkdir -p -- "$out"
cd -- "$out"
archive="chonk-$revision-linux-x64-cuda.tar.gz"
tmp=$(mktemp -d "$PWD/receive.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
if [[ -n $host ]]; then
    [[ $host =~ ^([a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ ]]
    opts=(-o BatchMode=yes)
    if [[ -n ${CHONK_BUILD_IDENTITY:-} ]]; then opts+=(-i "$CHONK_BUILD_IDENTITY"); fi
    work=$(ssh "${opts[@]}" "$host" 'mktemp -d chonk-build.XXXXXXXX')
    [[ $work =~ ^chonk-build\.[a-zA-Z0-9]{8}$ ]]
    echo "Building in $host:~/$work (archive retained on builder)"
    ssh "${opts[@]}" "$host" "cd $work && bash -s -- $revision $arch $jobs $builder" < "$here/build-archive.sh"
    scp "${opts[@]}" "$host:$work/$archive" "$host:$work/$archive.sha256" "$tmp/"
else
    (cd "$tmp" && bash "$here/build-archive.sh" "$revision" "$arch" "$jobs" "$builder")
fi
(cd "$tmp" && sha256sum "$archive" | cmp - "$archive.sha256")
test "$(tar -xOzf "$tmp/$archive" "${archive%.tar.gz}/REVISION")" = "$revision"
mv "$tmp/$archive" "$tmp/$archive.sha256" .
python3 -I - "$archive" <<'PY'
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
