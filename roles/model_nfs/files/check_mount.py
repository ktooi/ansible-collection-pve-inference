"""Reject conflicting mounts and fstab entries before touching a model export."""

import json
from pathlib import Path
import subprocess
import sys


def inspect(target, source, access, active, fstab, required=False, version=None):
    if target.resolve() != target:
        sys.exit(f"Symlinks are not allowed in mount path {target}.")
    for table, rows in (("mounted", active), ("fstab", fstab)):
        if len(rows) > 1:
            sys.exit(f"Multiple {table} entries for {target}.")
        if rows:
            row = rows[0]
            if row["target"] != str(target) or row["source"] != source or row["fstype"] not in ("nfs", "nfs4"):
                sys.exit(f"Refusing to replace a different {table} filesystem at {target}.")
    if not active:
        if required:
            sys.exit(f"Expected {source} mounted at {target}.")
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            sys.exit(f"Refusing to hide existing files at {target}.")
    elif access not in active[0]["options"].split(","):
        sys.exit(f"Mount {target} is not {access}. Change access in a maintenance window.")
    elif version:
        options = active[0]["options"].split(",")
        actual = next((v[5:] for v in options if v.startswith("vers=")), "")
        if actual != version and not (version == "4" and actual.startswith("4.")):
            sys.exit(f"Expected NFS {version} at {target}, found {actual or 'unknown'}. Check the live mount.")


def entries(target, *flags):
    result = subprocess.run(
        ["findmnt", *flags, "--json", "--list", "--mountpoint", str(target), "--output", "TARGET,SOURCE,FSTYPE,OPTIONS"],
        text=True, capture_output=True)
    if result.returncode == 1 and not result.stdout and not result.stderr:
        return []
    result.check_returncode()
    return json.loads(result.stdout)["filesystems"]


if __name__ == "__main__":
    path = Path(sys.argv[1])
    inspect(path, sys.argv[2], sys.argv[3], entries(path), entries(path, "--fstab"),
            required=sys.argv[4] == "after", version=sys.argv[5])
