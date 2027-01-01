#!/usr/bin/env bash
# Run in a private, empty directory. Invoked by build-fork.sh on the selected builder.
set -euo pipefail
umask 022
revision=${1:?}
arch=${2:?}
jobs=${3:?}
builder=${4:?}
base=5090ef2882aa8c665218b633b840ef48afd186c0
[[ $revision =~ ^[0-9a-f]{40}$ && $arch =~ ^[0-9]+a?$ && $jobs =~ ^[1-9][0-9]*$ ]]
work=$(mktemp -d "$PWD/work.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
repo="$work/repo.git"
git init --bare -q "$repo"
git -C "$repo" fetch --depth=1 --no-tags https://github.com/ktooi/chonk.cpp.git "$revision"
test "$(git -C "$repo" rev-parse FETCH_HEAD)" = "$revision"
mkdir "$work/src" "$work/dist"
git -C "$repo" archive "$revision" LICENSE chonk_launch.py scripts/Containerfile.linux-cuda \
    scripts/build_linux_cuda.sh patches/chonk-v2.4.patch | tar -xf - -C "$work/src"
args=(--v2.4 --portable --cuda-archs "$arch" --bundle-cuda-libs
      --cmake-arg "-DCMAKE_CUDA_FLAGS=--threads 1" -j "$jobs")
export CHONK_ENGINE_COMMIT="$revision" LLAMA_CPP_BASE_SHA="$base"
case "$builder" in
    docker)
        docker build -q - < "$work/src/scripts/Containerfile.linux-cuda" > "$work/image"
        uid="$(id -u):$(id -g)"
        if docker info --format '{{json .SecurityOptions}}' | grep -q 'name=rootless'; then
            uid=0:0
        fi
        docker run --rm --user "$uid" -e HOME=/tmp -e CHONK_ENGINE_COMMIT -e LLAMA_CPP_BASE_SHA \
            -v "$work/src:/src:ro" -v "$work/dist:/dist" --entrypoint bash "$(tail -1 "$work/image")" \
            scripts/build_linux_cuda.sh "${args[@]}" --src /dist/base --build-dir /dist/build
        ;;
    native)
        unset LLAMA_CPP_REPO
        bash "$work/src/scripts/build_linux_cuda.sh" "${args[@]}" \
            --src "$work/dist/base" --build-dir "$work/dist/build"
        ;;
    *) exit 2 ;;
esac
bundle="chonk-$revision-linux-x64-cuda"
dest="$work/$bundle"
mkdir -p "$dest/bin"
cp "$work/src/"{LICENSE,chonk_launch.py} "$dest/"
cp "$work/dist/base/LICENSE" "$dest/LICENSE-llama.cpp.txt"
cp -L "$work/dist/build/bin/llama-server" "$dest/bin/"
cp -a "$work/dist/build/bin/"lib*.so* "$dest/bin/"
test -x "$dest/bin/llama-server"
test -z "$(find "$dest/bin" -xtype l -print -quit)"
for lib in libggml-cuda libcudart libcublas libcublasLt; do
    compgen -G "$dest/bin/$lib.so*" >/dev/null || { echo "Missing $lib" >&2; exit 1; }
done
printf '%s\n' "$revision" > "$dest/REVISION"
tar -C "$work" -czf "$bundle.tar.gz" "$bundle"
sha256sum "$bundle.tar.gz" | tee "$bundle.tar.gz.sha256"
