"""Plan model storage changes without replacing existing PVE settings."""

from collections.abc import Mapping
from pathlib import PurePosixPath
import re

from ansible.errors import AnsibleFilterError


def model_bind_required(config, slot, source, target, read_only):
    desired = PurePosixPath(target)
    found = False
    for line in config.splitlines():
        key, _, value = line.partition(":")
        if key == "lxc.mount.entry":
            raw = value.split()
            if len(raw) < 2:
                raise AnsibleFilterError("Cannot identify the target of a raw LXC mount.")
            path = PurePosixPath("/", raw[1])
            if path == desired or path in desired.parents or desired in path.parents:
                raise AnsibleFilterError(f"CT path {target} overlaps a raw LXC mount.")
            continue
        if not re.fullmatch(r"mp\d+", key):
            continue
        volume, *options = value.strip().split(",")
        fields = dict(part.split("=", 1) for part in options if "=" in part)
        if "mp" not in fields:
            raise AnsibleFilterError(f"Cannot identify CT mount path for {key}.")
        path = PurePosixPath(fields["mp"])
        if key == slot:
            if (found or volume.removeprefix("volume=") != source or path != desired
                    or fields.get("ro", "0") != str(int(read_only))):
                raise AnsibleFilterError(f"Refusing to replace existing CT mount {slot}.")
            found = True
        elif path == desired or path in desired.parents or desired in path.parents:
            raise AnsibleFilterError(f"CT path {target} overlaps {key}.")
    return not found


def nfs_mount_features(features):
    """Add only the nfs filesystem to a PVE features property string."""
    parts = features.split(",") if features else []
    mounts = [i for i, part in enumerate(parts) if part.startswith("mount=")]
    if len(mounts) > 1 or any(not part.partition("=")[2] for part in parts):
        raise AnsibleFilterError("Ambiguous PVE features. Inspect pct config before adding mount=nfs.")
    if not mounts:
        parts.append("mount=nfs")
    else:
        index = mounts[0]
        allowed = re.split(r"[; ]+", parts[index].partition("=")[2])
        if "nfs" not in allowed:
            parts[index] = "mount=" + ";".join([*allowed, "nfs"])
    return ",".join(parts)


def model_nfs_config(settings):
    """Normalize the common guest declaration before either side changes a mount."""
    if not isinstance(settings, Mapping) or set(settings) - {"src", "path", "mount_in_ct", "read_only", "version"}:
        raise AnsibleFilterError("ct_model_nfs accepts src, path, mount_in_ct, read_only and version.")
    config = {"mount_in_ct": False, "read_only": True, "version": "4.1", **settings}
    path = config.get("path")
    src = config.get("src")
    if (not isinstance(path, str) or not re.fullmatch(r"(/[a-zA-Z0-9_.+-]+){2,}", path)
            or {".", ".."}.intersection(path.split("/"))):
        raise AnsibleFilterError("Set ct_model_nfs.path to a dedicated absolute guest path such as /mnt/models.")
    if (not isinstance(src, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*:/(?:[A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+-]+)*)?", src)
            or {".", ".."}.intersection(src.split("/"))):
        raise AnsibleFilterError("Set ct_model_nfs.src to server:/export.")
    if not all(isinstance(config[key], bool) for key in ("mount_in_ct", "read_only")):
        raise AnsibleFilterError("Use YAML booleans for ct_model_nfs.mount_in_ct and read_only.")
    if config["version"] not in ("3", "4", "4.0", "4.1", "4.2"):
        raise AnsibleFilterError("Use a quoted NFS version in ct_model_nfs.version.")
    return config


def model_nfs_unit(settings):
    """Keep the mount dependency and live export check in each managed unit."""
    config = model_nfs_config(settings)
    mode = "ro" if config["read_only"] else "rw"
    return (
        f"[Unit]\nRequiresMountsFor={config['path']}\n"
        f"[Service]\nExecStartPre=/usr/bin/findmnt -rn -M {config['path']} "
        f"-S {config['src']} -t nfs,nfs4 -O {mode}"
    )


class FilterModule:
    def filters(self):
        return {
            "model_bind_required": model_bind_required,
            "nfs_mount_features": nfs_mount_features,
            "model_nfs_config": model_nfs_config,
            "model_nfs_unit": model_nfs_unit,
        }
