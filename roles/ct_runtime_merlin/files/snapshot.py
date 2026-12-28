"""Inspect the seven runtime files without writing to the model filesystem."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess


def inspect(mount, model, files, verify, download, reserve):
    if (mount.resolve() != mount or not mount.is_mount()
            or mount.stat().st_dev == Path("/").stat().st_dev):
        raise ValueError(f"Expected a separate model filesystem on {mount}")
    if model.resolve() != model or mount not in model.parents:
        raise ValueError(f"Expected a real directory under {mount}")
    if any(p.is_mount() for p in [model, *model.parents] if mount in p.parents):
        raise ValueError("Nested model mounts are not supported")
    names = {f["name"] for f in files}
    if model.exists():
        for path in model.iterdir():
            if path.name not in names and (path.suffix in (".safetensors", ".gguf", ".bin", ".pt")
                                           or path.name == "config.json"):
                raise ValueError(f"Unexpected {path.name} in Mistral checkpoint")
    pending = []
    for item in files:
        path = model / item["name"]
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.is_mount())):
            raise ValueError(f"Unsafe model file {path}")
        if not path.exists() or path.stat().st_size != item["size"]:
            pending.append(item)
            continue
        with path.open("rb") as stream:
            if verify and hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
                pending.append(item)
    if pending:
        if not download:
            raise ValueError("Missing, incomplete or corrupt files: " + ", ".join(i["name"] for i in pending))
        fs = subprocess.check_output(["findmnt", "-nro", "FSTYPE", "-M", str(mount)], text=True).strip()
        space = os.statvfs(mount)
        if fs not in ("ext4", "xfs", "btrfs", "zfs") or space.f_flag & os.ST_RDONLY:
            raise ValueError("Mirror downloads require writable local model storage")
        if space.f_bavail * space.f_frsize < sum(i["size"] for i in pending) + reserve * 2**30:
            raise ValueError("Insufficient space for pending weights and reserve")
    return pending


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mount", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--reserve", type=int, default=0)
    args = parser.parse_args()
    manifest = json.loads(Path(__file__).with_name("nemochonk.json").read_text())
    try:
        pending = inspect(args.mount, args.model, manifest, args.verify, args.download, args.reserve)
        print(json.dumps([item["name"] for item in pending]))
    except (ValueError, OSError) as error:
        parser.error(str(error))
