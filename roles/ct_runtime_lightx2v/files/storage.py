"""Verify both pinned files and plan transfers before installing the runtime."""

import hashlib
import json
import os
from pathlib import Path
import sys

GIB = 1024**3


def matches(path, item):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        sys.exit(f"Refusing non-regular checkpoint {path}.")
    if not path.exists() or path.stat().st_size != item["size"]:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024**2), b""):
            digest.update(chunk)
    return digest.hexdigest() == item["sha256"]


def check_space(mount, pending, reserve):
    stats = os.statvfs(mount)
    if stats.f_flag & os.ST_RDONLY:
        sys.exit("Cannot repair missing or damaged weights on read-only storage.")
    free = stats.f_bavail * stats.f_frsize
    needed = sum(f["size"] for f in pending) + reserve * GIB
    if free < needed:
        sys.exit(f"{mount} has {free / GIB:.2f} GiB free, needs {needed / GIB:.2f} GiB including reserve.")


def plan(mount, directory, files, source, reserve):
    if mount not in directory.parents or directory.resolve() != directory:
        sys.exit(f"Expected a model directory below {mount} without symlinks.")
    if source != "local":
        if not mount.is_mount() or mount.stat().st_dev == Path("/").stat().st_dev:
            sys.exit(f"Mount a separate filesystem at {mount} before downloading. Check the PVE pool too.")
        for path in (directory, *directory.parents):
            if path == mount:
                break
            if path.is_mount() or (path.exists() and not path.is_dir()):
                sys.exit(f"Unexpected nested mount or non-directory at {path}.")
    pending = [f for f in files if not matches(directory / f["name"], f)]
    if pending:
        if source == "local":
            names = ", ".join(f["name"] for f in pending)
            sys.exit(f"Missing or corrupt RelayVSR files in {directory}: {names}. Stage them or select hub or mirror.")
        check_space(mount, pending, reserve)
    return [f["name"] for f in pending]


if __name__ == "__main__":
    print(json.dumps(plan(Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3]), sys.argv[4], int(sys.argv[5]))))
