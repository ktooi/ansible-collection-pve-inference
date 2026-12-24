"""Plan model storage changes without replacing existing PVE settings."""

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


class FilterModule:
    def filters(self):
        return {"model_bind_required": model_bind_required, "nfs_mount_features": nfs_mount_features}
