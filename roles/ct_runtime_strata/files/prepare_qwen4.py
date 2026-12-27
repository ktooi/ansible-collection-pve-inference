"""Prepare Strata's mapped GGUF pack on local storage, leaving the selected weights in place."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys


def identity(shards):
    # NAS syncs can preserve a file's size and mtime across a replacement.
    result = []
    for path in shards:
        st = path.stat()
        result.append((str(path), st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino))
    return result


def inventory(folder):
    return {str(p.relative_to(folder)): p.stat().st_size
            for p in folder.rglob("*") if p.is_file() and p.name != "complete.json"}


def inspect_gguf(shards):
    from gguf_reader import GGUFFile
    from qwen4_intake import geometry_qwen4, match_known_shape

    first = shards[0]
    trunk = GGUFFile(first)
    meta = trunk.metadata
    if meta.get("general.architecture") != "qwen4exp":
        sys.exit(f"{first} requires the qwen4exp architecture.")
    shape, problems = geometry_qwen4(meta, "qwen4exp", None)
    if problems:
        sys.exit("Invalid Qwen4 metadata. " + ". ".join(problems))
    if match_known_shape(shape) != "q4_lite" or shape.n_expert != 256:
        sys.exit(f"{first} does not match Qwen4 35B-A3B (q4_lite, 256 experts).")
    if not any(t.name.endswith(".attn_qkv_gate.weight") for t in trunk.tensors):
        sys.exit(f"{first} lacks the merged Qwen4 tensors required by qwen4_direct.")

    ple = None
    for path in shards:
        part = trunk if path == first else GGUFFile(path)
        if any(t.name == "per_layer_token_embd.weight" for t in part.tensors):
            if ple is not None:
                sys.exit("Multiple Qwen4 PLE tables in the selected GGUF files.")
            ple = path
        if (path != first and meta.get("split.count", 1) == 1
                and (len(part.tensors) != 1 or ple != path)):
            sys.exit(f"{path} must be a standalone PLE table or part of a numbered GGUF split.")
    if ple is None:
        sys.exit("The selected GGUF set lacks the Qwen4 PLE table.")
    return ple


def main(terminal, model_dir, manifest, root):
    sys.path[:0] = [str(terminal), str(terminal / "tools")]
    from strata_control import qwen4_family

    shards = [model_dir / f["name"] for f in manifest]
    source = identity(shards)
    for item, (path, size, *_) in zip(manifest, source):
        if not size or size != item.get("size", size):
            sys.exit(f"Unexpected GGUF size for {path}.")
    ple = inspect_gguf(shards)

    # Absolute source paths are embedded in the maps. Never reuse them after a move or repair.
    cache = root / hashlib.sha256(json.dumps(source).encode()).hexdigest()[:24]
    result = {"path": str(cache), "ple": str(ple)}
    marker = cache / "complete.json"
    if marker.is_file() and marker.read_text() == json.dumps(inventory(cache), sort_keys=True):
        print(json.dumps({**result, "changed": False}))
        return

    cache.mkdir(parents=True, exist_ok=True)
    marker.unlink(missing_ok=True)
    subprocess.run([sys.executable, "-B", str(terminal / "tools/qwen4_direct.py"),
                    "--gguf", str(shards[0]), "--out", str(cache)], stdout=sys.stderr, check=True)
    qwen4_family.ensure_gguf_profile(cache / "expert-profile.bin", backend="cuda")
    files = inventory(cache)
    for name in ("pack/index.txt", "pack/native_experts.txt", "pack/dense.bin", "expert-profile.bin",
                 "pack/tokenizer/vocab.json", "pack/tokenizer/merges.txt", "pack/tokenizer/token_type.json",
                 "pack/tokenizer/tokenizer.json"):
        if not files.get(name):
            sys.exit(f"Incomplete Qwen4 preparation, missing {name}.")
    if source != identity(shards):
        sys.exit("The Qwen4 shards changed during preparation. Finish syncing and retry.")
    marker.write_text(json.dumps(files, sort_keys=True))
    print(json.dumps({**result, "changed": True}))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3]), Path(sys.argv[4]))
