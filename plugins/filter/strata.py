"""Validate the files Strata will open for a custom Qwen4 deployment."""

import re
from collections.abc import Mapping, Sequence

from ansible.errors import AnsibleFilterError


# Both iq_pack.Model and the CUDA engine discover siblings from this suffix.
_SPLIT = re.compile(r"(.+)-([0-9]{5})-of-([0-9]{5})\.gguf")


def strata_gguf_files(files, verify_hash, download):
    if not isinstance(files, Sequence) or isinstance(files, (str, bytes)) or not files:
        raise AnsibleFilterError("ct_runtime_strata_model_files must be a nonempty list of GGUF files.")

    names = []
    for index, item in enumerate(files):
        label = f"Strata GGUF file #{index + 1}"
        if not isinstance(item, Mapping) or set(item) - {"name", "size", "sha256"}:
            raise AnsibleFilterError(f"{label} must use only name, size and sha256.")
        name = item.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.gguf", name):
            raise AnsibleFilterError(f"{label} requires a .gguf basename without paths or whitespace.")
        names.append(name)
        if download or "size" in item:
            size = item.get("size")
            if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
                raise AnsibleFilterError(f"{label} requires a positive integer size in bytes.")
        if download or verify_hash or "sha256" in item:
            digest = item.get("sha256")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                raise AnsibleFilterError(f"{label} requires a 64-digit sha256 for verification or download.")

    if len(names) != len(set(names)):
        raise AnsibleFilterError("Strata GGUF names must be unique.")
    split = _SPLIT.fullmatch(names[0])
    if split:
        prefix, _, count = split.groups()
        if int(count) != len(names) or any(
            name != f"{prefix}-{i:05d}-of-{count}.gguf" for i, name in enumerate(names, 1)
        ):
            raise AnsibleFilterError("List every GGUF shard in order starting at 00001 with the same prefix and count.")
    elif len(names) > 2 or (len(names) == 2 and _SPLIT.fullmatch(names[1])):
        raise AnsibleFilterError("Use one GGUF with an optional separate PLE table or a complete numbered split.")
    return files


class FilterModule:
    def filters(self):
        return {"strata_gguf_files": strata_gguf_files}
