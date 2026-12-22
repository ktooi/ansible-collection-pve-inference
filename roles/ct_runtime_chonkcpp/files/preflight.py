"""Check the Linux bundle prerequisites and plan downloads on a dedicated mount."""

import hashlib
import json
import os
from pathlib import Path
import sys

GIB = 1024**3


def check_cpu():
    flags = {"avx2", "fma", "f16c", "bmi2"}
    rows = [line.partition(":")[2].split() for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("flags")]
    if not rows or any(flags.difference(row) for row in rows):
        sys.exit("The chonk.cpp Linux x64 release needs AVX2, FMA, F16C and BMI2 on every CPU.")


def check_limits(files, memory_max):
    # Match the v2.0.1 CPU MoE launcher's estimate. Its MemAvailable check
    # at startup can reflect the host rather than the CT's hard limit.
    if memory_max.is_file():
        limit = memory_max.read_text().strip()
        required = sum(item["size"] for item in files) + GIB
        if limit.isdecimal() and int(limit) < required:
            sys.exit(f"CT memory.max is below the chonk.cpp RAM estimate of {required / GIB:.2f} GiB.")


def verify_storage(mount, directory):
    if mount.resolve() != mount or not mount.is_mount() or mount.stat().st_dev == Path("/").stat().st_dev:
        sys.exit(f"Mount a separate model filesystem at {mount}. Check physical PVE pool space too.")
    if mount not in directory.parents or directory.resolve() != directory:
        sys.exit(f"Model directory must be below {mount} without symlinks.")
    for path in (directory, *directory.parents):
        if path == mount:
            break
        if path.is_mount() or (path.exists() and not path.is_dir()):
            sys.exit(f"Unexpected nested mount or non-directory at {path}.")


def matches(path, item):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        sys.exit(f"Refusing non-regular file {path.name}.")
    if not path.exists() or path.stat().st_size != item["size"]:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024**2), b""):
            digest.update(chunk)
    return digest.hexdigest() == item["sha256"]


def plan(mount, directory, files, reserve_gib):
    verify_storage(mount, directory)
    pending = [f for f in files if not matches(directory / f["name"], f)]
    if pending:
        stats = os.statvfs(mount)
        if stats.f_flag & os.ST_RDONLY:
            sys.exit("Missing or corrupt GGUF on read-only storage. Verify the source copy.")
        free = stats.f_bavail * stats.f_frsize
        needed = sum(f["size"] for f in pending) + reserve_gib * GIB
        if free < needed:
            sys.exit(f"{mount} has {free / GIB:.2f} GiB free, needs {needed / GIB:.2f} GiB including reserve.")
    return [f["name"] for f in pending]


if __name__ == "__main__":
    check_cpu()
    files = json.loads(sys.argv[3])
    check_limits(files, Path("/sys/fs/cgroup/memory.max"))
    print(json.dumps(plan(Path(sys.argv[1]), Path(sys.argv[2]), files, int(sys.argv[4]))))
