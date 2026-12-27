"""Check on-disk NVIDIA modules without loading them or modifying the boot selection."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys


def command(*args, optional=False):
    result = subprocess.run(args, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
    if result.returncode:
        if optional:
            return ""
        raise ValueError(f"{' '.join(args)} failed: {result.stderr.strip() or result.returncode}")
    return result.stdout.strip()


def inspect_kernel(release, status):
    # Other DKMS packages (e.g. nvidia-fs) cannot establish driver readiness.
    records = [line for line in status.splitlines() if re.match(r"^nvidia(?:-current|-open)?[/,]", line)]
    installed = re.compile(rf",\s*{re.escape(release)},\s*[^:]+:\s*installed(?:\s|$)")
    if records and not any(installed.search(line) for line in records):
        raise ValueError(f"NVIDIA DKMS is not installed for {release}. Check dkms status and the DKMS build log.")

    for name in ("nvidia", "nvidia-current"):
        core = command("modinfo", "-k", release, "-n", name, optional=True)
        if core and Path(core).is_file():
            break
    else:
        raise ValueError(f"Cannot resolve an NVIDIA core module for {release}. Check DKMS and depmod.")

    versions = []
    for module in (name, name + "-uvm"):
        path = core if module == name else command("modinfo", "-k", release, "-n", module, optional=True)
        if not path or not Path(path).is_file():
            raise ValueError(f"Cannot resolve {module} for {release}. Check DKMS and depmod.")
        magic = command("modinfo", "-F", "vermagic", path).split()
        if not magic or magic[0] != release:
            raise ValueError(f"{path} has the wrong vermagic for {release}.")
        versions.append(command("modinfo", "-F", "version", path))
    if not versions[0] or versions[0] != versions[1]:
        raise ValueError(f"Driver and UVM versions for {release} do not match: {versions}")
    return {"module": name, "version": versions[0]}


def check(releases):
    status = command("dkms", "status")
    result = {k: inspect_kernel(k, status) for k in releases}
    if len({record["version"] for record in result.values()}) != 1:
        raise ValueError(f"NVIDIA driver versions differ across the selected kernels: {result}")
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(check(sys.argv[1:])))
    except (ValueError, OSError) as exc:
        sys.exit(f"NVIDIA kernel check failed. {exc} Resolve this before rebooting.")
