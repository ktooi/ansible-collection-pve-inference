"""Start the pinned LightX2V entry point with private Prometheus metrics."""

from functools import partial
from pathlib import Path
import sys

# Import only the root-owned checkout and the isolated environment.
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))


def probe(expected, codec):
    import av
    import torch

    count = torch.cuda.device_count()
    if count != expected:
        sys.exit(f"RelayVSR requires {expected} visible GPU(s), torch sees {count}. Check CUDA indices, CT devices and driver libraries.")
    for index in range(count):
        if torch.cuda.get_device_capability(index)[0] < 8:
            sys.exit(f"GPU {index} lacks native BF16 support. Select Ampere or newer GPUs.")
        with torch.cuda.device(index):
            torch.empty(1, device="cuda", dtype=torch.bfloat16)
    av.codec.Codec(codec, "w")
    from lightx2v.server.__main__ import main
    from lightx2v.models.runners.relayvsr.relayvsr_runner import validate_config

    validate_config({})


def validate(directory, scale):
    from lightx2v.models.networks.relayvsr.geometry import RelayVSRGeometry
    from lightx2v.models.networks.relayvsr.model import validate_checkpoint_configs
    from lightx2v.models.networks.relayvsr.weights import checkpoint_config, resolve_checkpoints

    geometry = RelayVSRGeometry(scale)
    wan, flash = resolve_checkpoints({"model_path": directory}, geometry)
    validate_checkpoint_configs(checkpoint_config(wan, "wan", geometry), checkpoint_config(flash, "flash", geometry), geometry)


def serve():
    from lightx2v.server.__main__ import main
    from lightx2v.server.metrics import metrics

    # In 0.6.1 --host only affects FastAPI. Constrain the separate listener.
    metrics.start_http_server = partial(metrics.start_http_server, addr="127.0.0.1")
    main()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        probe(int(sys.argv[2]), sys.argv[3])
    elif sys.argv[1:2] == ["--validate"]:
        validate(sys.argv[2], int(sys.argv[3]))
    else:
        serve()
