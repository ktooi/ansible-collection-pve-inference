"""Prepare Strata's mapped GGUF pack on local storage, leaving both shards in place."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys


def identity(shards):
    return [(str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in shards]


def inventory(folder):
    return {str(p.relative_to(folder)): p.stat().st_size
            for p in folder.rglob("*") if p.is_file() and p.name != "complete.json"}


def main(terminal, first, second, root):
    sys.path[:0] = [str(terminal), str(terminal / "tools")]
    from gguf_reader import GGUFFile
    from strata_control import qwen4_family

    shards = [first, second]
    source = identity(shards)
    trunk = GGUFFile(first)
    meta = trunk.metadata
    if (meta.get("general.architecture") != "qwen4exp"
            or meta.get("qwen4exp.block_count", 0) - meta.get("qwen4exp.nextn_predict_layers", 0) != 40
            or not any(t.name.endswith(".attn_qkv_gate.weight") for t in trunk.tensors)):
        sys.exit(f"{first} is not the expected Qwen4 35B-A3B GGUF.")
    if not any(t.name == "per_layer_token_embd.weight" for t in GGUFFile(second).tensors):
        sys.exit(f"{second} lacks the Qwen4 PLE table.")

    # Absolute source paths are embedded in the maps. Never reuse them after a move or repair.
    cache = root / hashlib.sha256(json.dumps(source).encode()).hexdigest()[:24]
    marker = cache / "complete.json"
    if marker.is_file() and marker.read_text() == json.dumps(inventory(cache), sort_keys=True):
        print(json.dumps({"path": str(cache), "changed": False}))
        return

    cache.mkdir(parents=True, exist_ok=True)
    marker.unlink(missing_ok=True)
    subprocess.run([sys.executable, "-B", str(terminal / "tools/qwen4_direct.py"),
                    "--gguf", str(first), "--out", str(cache)], stdout=sys.stderr, check=True)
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
    print(json.dumps({"path": str(cache), "changed": True}))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
