"""Guard the upstream fresh-venv installer under the checkout's flock."""

import os
from pathlib import Path
import sys
import tempfile


def prepare(tree, recover):
    venv = tree / "venv"
    # Recheck under the lock in case another play completed after Ansible's stat.
    if any(os.path.lexists(tree / marker) for marker in (
            ".build-source", ".build-products", ".build-products.sha256", ".merlin-runtime-access")):
        raise ValueError("Build receipts present. Inspect this checkout before retrying.")
    if not os.path.lexists(venv):
        return
    if not recover:
        raise ValueError("Existing venv. Inspect it before setting ct_runtime_merlin_recover_incomplete_venv: true.")
    if venv.is_symlink() or not venv.is_dir() or venv.is_mount() or venv.stat().st_uid != os.geteuid():
        raise ValueError("Expected a real, installer-owned venv directory.")
    cfg = venv / "pyvenv.cfg"
    if (cfg.is_symlink() or not cfg.is_file() or cfg.stat().st_uid != os.geteuid()
            or not any(line.startswith("uv = ") for line in cfg.read_text().splitlines())):
        raise ValueError("Cannot identify an installer-owned uv environment.")
    if any(os.path.lexists(venv / "bin" / name) for name in ("merlin", "vllm")):
        raise ValueError("An installed launcher exists. Inspect this environment manually.")
    # Keep it private, outside the tree that receives recursive service ACLs.
    saved = Path(tempfile.mkdtemp(prefix=f".partial-{tree.name[:12]}-", dir=tree.parent)) / "venv"
    venv.rename(saved)
    print(f"Saved partial venv at {saved}", flush=True)


if __name__ == "__main__":
    tree = Path.cwd()
    try:
        prepare(tree, sys.argv[1:] == ["recover"])
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
    os.execl("/bin/bash", "bash", "release/install-env.sh", str(tree / "venv"))
