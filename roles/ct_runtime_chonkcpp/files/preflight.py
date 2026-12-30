"""Check the model mount during deployment, transfer and service startup."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

GIB = 1024**3


def check_cpu():
    flags = {"avx2", "fma", "f16c", "bmi2"}
    rows = [line.partition(":")[2].split() for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("flags")]
    if not rows or any(flags.difference(row) for row in rows):
        sys.exit("The chonk.cpp Linux x64 release needs AVX2, FMA, F16C and BMI2 on every CPU.")


def ram_plan(sources, refs, modes, shared_worker_gib):
    """Count each shared target once, and each draft or auxiliary table per worker."""
    files, seen, overhead = [], set(), 0
    for ref, mode in zip(refs, modes, strict=True):
        source = sources[ref]
        if mode == "off":
            files.extend(source["files"])
            overhead += 1
            continue
        overhead += shared_worker_gib
        group = (ref, mode == "memfd")
        for item in source["files"]:
            if group not in seen or item in (source.get("draft"), source.get("host_table")):
                files.append(item)
        seen.add(group)
    return files, overhead


def check_limits(files, memory_max, workers=1, meminfo=Path("/proc/meminfo"), overhead_gib=None):
    required = sum(item["size"] for item in files) + GIB * (workers if overhead_gib is None else overhead_gib)
    limits = {}
    if memory_max.is_file():
        limit = memory_max.read_text().strip()
        if limit.isdecimal():
            limits["CT memory.max"] = int(limit)
    # A parent cgroup can cap a CT even when memory.max reads "max".
    # LXCFS can expose that cap in MemTotal. MemAvailable falls as workers start.
    if workers > 1 and meminfo.is_file():
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemTotal:"):
                fields = line.split()
                if len(fields) == 3 and fields[1].isdecimal() and fields[2] == "kB":
                    limits["MemTotal"] = int(fields[1]) * 1024
                break
    if limits:
        source = min(limits, key=limits.get)
        if limits[source] < required:
            sys.exit(f"{source} ({limits[source] / GIB:.2f} GiB) is below the chonk.cpp RAM estimate "
                     f"of {required / GIB:.2f} GiB for {workers} worker(s). "
                     "Reduce the enabled instances or increase guest RAM.")


def verify_storage(mount, directory, nfs_src="", read_only=True):
    if mount.resolve() != mount or not mount.is_mount() or mount.stat().st_dev == Path("/").stat().st_dev:
        sys.exit(f"Mount a separate model filesystem at {mount}. Check physical PVE pool space too.")
    if directory.resolve() != directory or not directory.is_relative_to(mount):
        sys.exit(f"Model directory must be on {mount} without symlinks.")
    for path in (directory, *directory.parents):
        if path == mount:
            break
        if path.is_mount() or (path.exists() and not path.is_dir()):
            sys.exit(f"Unexpected nested mount or non-directory at {path}.")
    if nfs_src:
        result = subprocess.run(
            ["findmnt", "--json", "--target", str(directory if directory.exists() else mount),
             "--output", "TARGET,SOURCE,FSTYPE,OPTIONS"], capture_output=True, text=True, check=True)
        info = json.loads(result.stdout)["filesystems"][0]
        if info["target"] != str(mount) or info["fstype"] not in ("nfs", "nfs4") or info["source"] != nfs_src:
            sys.exit(f"Expected NFS export {nfs_src} at {mount}, found {info['fstype']} {info['source']} at {info['target']}.")
        mode = "ro" if read_only else "rw"
        if mode not in info["options"].split(","):
            sys.exit(f"Expected {mode} NFS access at {mount}. Check the mount and the PVE bind mode.")


def matches(path, item, verify_hash=True):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        sys.exit(f"Refusing non-regular file {path.name}.")
    if not path.exists() or path.stat().st_size != item["size"]:
        return False
    with path.open("rb") as stream:
        if not verify_hash:
            return True
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(4 * 1024**2), b""):
            digest.update(chunk)
    return digest.hexdigest() == item["sha256"]


def plan(mount, directory, files, reserve_gib, nfs_src="", download=True, verify_hash=True, read_only=True, reserved=0):
    verify_storage(mount, directory, nfs_src, read_only)
    pending = [f for f in files if not matches(directory / f["name"], f, verify_hash)]
    if pending:
        if not download:
            names = ", ".join(f["name"] for f in pending)
            sys.exit(f"Missing or invalid GGUF in {directory}: {names}. Model downloads are disabled. "
                     "Set ct_runtime_chonkcpp_mirror_url and enable downloads, or stage the files.")
        stats = os.statvfs(mount)
        if (nfs_src and read_only) or stats.f_flag & os.ST_RDONLY:
            sys.exit("Missing or corrupt GGUF on read-only storage. Verify the source copy.")
        free = stats.f_bavail * stats.f_frsize
        needed = sum(f["size"] for f in pending) + reserve_gib * GIB + reserved
        if free < needed:
            sys.exit(f"{mount} has {free / GIB:.2f} GiB free, needs {needed / GIB:.2f} GiB including reserve.")
    return [f["name"] for f in pending]


def download(mount, directory, nfs_src, mirror, timeout, verify_hash, item):
    """Pin the mount as cwd and publish only a complete, validated file."""
    from urllib.request import ProxyHandler, build_opener

    os.chdir(mount)
    verify_storage(mount, directory, nfs_src, False)
    device = os.stat(".").st_dev
    if not os.path.samestat(os.stat("."), mount.stat()):
        sys.exit("The model mount changed before transfer.")
    for part in directory.relative_to(mount).parts:
        Path(part).mkdir(exist_ok=True)
        descriptor = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.fstat(descriptor).st_dev != device:
                sys.exit("Unsafe path inside the model mount.")
            os.fchdir(descriptor)
        finally:
            os.close(descriptor)

    name = item["name"]
    target = Path(name)
    if target.is_symlink() or (target.exists() and not target.is_file()):
        sys.exit(f"Refusing non-regular file {name}.")
    staging = Path(f".{name}.part")
    try:
        stream = staging.open("xb")
    except FileExistsError:
        sys.exit(f"{staging} already exists. Check for another writer or an interrupted transfer.")
    try:
        digest = hashlib.sha256() if verify_hash else None
        received = 0
        with stream, build_opener(ProxyHandler({})).open(mirror.rstrip("/") + "/" + name, timeout=timeout) as response:
            for chunk in iter(lambda: response.read(4 * 1024**2), b""):
                received += len(chunk)
                if received > item["size"]:
                    sys.exit(f"Mirror sent too many bytes for {name}.")
                stream.write(chunk)
                if digest:
                    digest.update(chunk)
            if received != item["size"]:
                sys.exit(f"Incomplete {name}: received {received} bytes, expected {item['size']}.")
            if digest and digest.hexdigest() != item["sha256"]:
                sys.exit(f"SHA-256 mismatch for {name}.")
            if not nfs_src:
                os.fchmod(stream.fileno(), 0o644)
            stream.flush()
            os.fsync(stream.fileno())
        staging.replace(target)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise


def main():
    if sys.argv[1] == "--download":
        download(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5], int(sys.argv[6]),
                 json.loads(sys.argv[7]), json.loads(sys.argv[8]))
        return
    if sys.argv[1] == "--start":
        settings = json.loads(Path(sys.argv[2]).read_text())
        # Startup checks must not read tens of GiB or write to a shared mount.
        plan(Path(settings["mount"]), Path(settings["directory"]), settings["files"], 0,
             settings["nfs_src"], download=False, verify_hash=False, read_only=settings["read_only"])
        return
    check_cpu()
    if sys.argv[1] != "--plan":
        sys.exit("Expected --plan, --download or --start.")
    mount = Path(sys.argv[2])
    sources = {s["ref"]: s for s in json.loads(sys.argv[3])}
    refs = json.loads(sys.argv[4])
    files, overhead = ram_plan(sources, refs, json.loads(sys.argv[10]), int(sys.argv[11]))
    check_limits(files, Path("/sys/fs/cgroup/memory.max"), len(refs), overhead_gib=overhead)
    pending = {}
    reserved = 0
    for ref, source in sources.items():
        pending[ref] = plan(mount, Path(source["directory"]), source["files"], int(sys.argv[5]),
                            sys.argv[6], json.loads(sys.argv[7]), json.loads(sys.argv[8]),
                            json.loads(sys.argv[9]), reserved)
        reserved += sum(f["size"] for f in source["files"] if f["name"] in pending[ref])
    print(json.dumps(pending))


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Cannot check model storage: {exc}")
