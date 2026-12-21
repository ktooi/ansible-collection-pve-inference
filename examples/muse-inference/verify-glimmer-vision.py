"""Verify a trusted Glimmer 1.5 checkout against Git LFS and emit Ansible vars."""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path


VARIANT = 'cuda-int4-text-vision'
FILES = ('model.pte', 'aoti_cuda_blob.ptd', 'pos_embed.bin')


def verify(repo):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(repo), *args]).strip()

    revision = git('rev-parse', '--verify', 'HEAD^{commit}').decode('ascii')
    checksums = {}
    for name in FILES:
        relative = f'{VARIANT}/{name}'
        obj = f'{revision}:{relative}'
        # Never pipe a multi-GB binary through check_output.
        if int(git('cat-file', '-s', obj)) > 1024:
            raise SystemExit(f'Expected a Git LFS pointer at {obj}')
        pointer = git('cat-file', 'blob', obj)
        oid = re.search(rb'^oid sha256:([0-9a-f]{64})$', pointer, re.MULTILINE)
        size = re.search(rb'^size ([0-9]+)$', pointer, re.MULTILINE)
        if not pointer.startswith(b'version https://git-lfs.github.com/spec/v1\n') or not oid or not size:
            raise SystemExit(f'Invalid Git LFS pointer at {obj}')
        path = repo / relative
        if path.is_symlink() or not path.is_file() or not int(size[1]) or path.stat().st_size != int(size[1]):
            raise SystemExit(f'Missing or incomplete {path}. Run git lfs pull for {VARIANT}.')
        digest = hashlib.sha256()
        with path.open('rb') as source:
            for chunk in iter(lambda: source.read(8 * 1024 * 1024), b''):
                digest.update(chunk)
        if digest.hexdigest() != oid[1].decode('ascii'):
            raise SystemExit(f'{path} does not match the SHA-256 at {revision}')
        checksums[name] = digest.hexdigest()
    return {'muse_mirror_revision': revision, 'muse_mirror_sha256': checksums}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo', type=Path, help='Root of the trusted Git LFS checkout')
    args = parser.parse_args()
    print(json.dumps(verify(args.repo), indent=2))
