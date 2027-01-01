"""Check live Linux mappings without counting shared memory once per process."""

import json
from pathlib import Path
import subprocess
import sys


def unit_pids(service):
    group = subprocess.check_output(
        ["systemctl", "show", "--value", "--property=ControlGroup", service], text=True).strip()
    if not group.startswith("/") or group == "/" or ".." in group.split("/"):
        raise SystemExit(f"{service}: no active systemd control group")
    # The launcher may be the main PID. Inspect the server in the same unit.
    return (Path("/sys/fs/cgroup") / group.lstrip("/") / "cgroup.procs").read_text().split()


def arena(service):
    ids = set()
    for pid in unit_pids(service):
        try:
            with Path(f"/proc/{pid}/maps").open(errors="replace") as maps:
                for line in maps:
                    fields = line.split(maxsplit=5)
                    if len(fields) == 6 and fields[5].strip() in (
                            "/memfd:chonk-experts", "/memfd:chonk-experts (deleted)"):
                        if fields[1].endswith("s") and fields[4] != "0":
                            ids.add((fields[3], fields[4]))
        except (FileNotFoundError, ProcessLookupError):
            continue
    if len(ids) != 1:
        raise SystemExit(f"{service}: expected one chonk-experts memfd, found {len(ids)}")
    return ids.pop()


def verify(replicas):
    models, backings = {}, {}
    for service, model in replicas.items():
        identity = arena(service)
        if models.setdefault(model, identity) != identity:
            raise SystemExit(f"{service}: replicas of {model} use different allocations")
        if backings.setdefault(identity, model) != model:
            raise SystemExit(f"{service}: different model references share an allocation")


if __name__ == "__main__":
    verify(json.loads(sys.argv[1]))
