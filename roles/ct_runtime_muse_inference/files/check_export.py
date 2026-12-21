"""Inspect headers as the Muse user without loading multi-GB exports into memory."""

import sys
from pathlib import Path


model = Path(sys.argv[1])
files = [model, model.with_name('aoti_cuda_blob.ptd')]
if sys.argv[2] == 'vision':
    files.append(model.with_name('pos_embed.bin'))

for path in files:
    if not path.is_file():
        sys.exit(f"Missing local Muse export file: {path}")
    try:
        with path.open('rb') as stream:
            header = stream.read(128)
    except OSError as error:
        sys.exit(f"Cannot read local Muse export: {error}")
    if not header:
        sys.exit(f"Empty local Muse export file: {path}")
    if header.startswith(b'version https://git-lfs.github.com/spec/v1'):
        sys.exit(f"{path} is a Git LFS pointer. Run git lfs pull in the source clone and publish the actual file.")
