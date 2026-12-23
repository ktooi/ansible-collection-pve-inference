"""Plan a PVE bind without overwriting other CT mount points."""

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


class FilterModule:
    def filters(self):
        return {"model_bind_required": model_bind_required}
