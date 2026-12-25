"""Plan a Strata snapshot on an existing, dedicated CT filesystem."""

import hashlib
import json
import os
from pathlib import Path
import sys


def verify_mount(mount, model):
    if (mount.resolve() != mount or not mount.is_mount()
            or mount.stat().st_dev == Path("/").stat().st_dev):
        sys.exit(f"{mount} must be mounted on a separate filesystem. Check PVE thin-pool free space too.")
    if (model.resolve() != model or mount not in model.parents
            or (model.exists() and not model.is_dir())):
        sys.exit(f"Expected an ordinary directory below {mount} without symbolic links.")
    for parent in [model, *model.parents]:
        if parent == mount:
            break
        if parent.is_mount():
            sys.exit(f"Unexpected nested mount {parent}.")


def matches(path, entry, verify_hash):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        sys.exit(f"Refusing non-regular artifact {path.name}.")
    if not path.exists():
        return False
    size = path.stat().st_size
    if not size or size != entry.get("size", size):
        return False
    if not verify_hash:
        return True
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for buf in iter(lambda: stream.read(4 * 1024**2), b""):
            digest.update(buf)
    return digest.hexdigest() == entry["sha256"].lower()


def plan(mount, model, files, reserve_gib, verify_hash=True, download=True, custom=False):
    verify_mount(mount, model)
    names = {entry["name"] for entry in files}
    # Custom GGUF sets enumerate every file discovered by the loader.
    if not custom and model.exists():
        for path in model.iterdir():
            # Strata scans all shards and can switch formats if a GGUF is present.
            if path.name not in names and path.suffix.lower() in {".safetensors", ".gguf"}:
                sys.exit(f"Unexpected model file {path.name}. Use a dedicated snapshot directory.")
    pending = [f for f in files if not matches(model / f["name"], f, verify_hash)]
    if pending and download:
        stats = os.statvfs(mount)
        free = stats.f_bavail * stats.f_frsize
        needed = sum(f["size"] for f in pending) + reserve_gib * 1024**3
        if stats.f_flag & os.ST_RDONLY:
            sys.exit(f"{mount} is read-only and some files are missing or damaged.")
        if free < needed:
            sys.exit(f"{mount} has {free} bytes free, requires {needed} including reserve. Check PVE storage too.")
    return [f["name"] for f in pending]


if __name__ == "__main__":
    print(json.dumps(plan(Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3]), int(sys.argv[4]),
                          verify_hash=sys.argv[5] == "1", download=sys.argv[6] == "1",
                          custom=sys.argv[7] == "custom")))
