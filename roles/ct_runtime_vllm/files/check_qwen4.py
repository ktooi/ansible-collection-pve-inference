"""Check the installed vLLM build without loading Qwen4 weights."""

import errno
import math
import os
import sys
from pathlib import Path

import torch
from vllm.model_executor.models.registry import ModelRegistry
from vllm.reasoning import ReasoningParserManager
from vllm.tool_parsers import ToolParserManager


def gpu_access(nodes):
    # A CT may contain mode 0666 device nodes that its device cgroup rejects.
    # Check open(2) only on a count mismatch, without issuing any writes.
    errors = []
    for node in nodes:
        try:
            fd = os.open(node, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError as exc:
            errors.append(f"{node.name}={errno.errorcode.get(exc.errno, exc.errno)}")
        else:
            os.close(fd)
    return errors


if "Qwen4MoeForConditionalGeneration" not in ModelRegistry.get_supported_archs():
    sys.exit("This vLLM build lacks Qwen4MoeForConditionalGeneration. Install a Qwen4-capable build.")
if "qwen4" not in ReasoningParserManager.list_registered() or "qwen4" not in ToolParserManager.list_registered():
    sys.exit("This vLLM build lacks the Qwen4 reasoning or tool parser.")

tp, pp = map(int, sys.argv[1:3])
required = tp * pp
visible = torch.cuda.device_count()
if visible < required:
    nodes = sorted(
        p for p in Path("/dev").glob("nvidia[0-9]*")
        if p.name.removeprefix("nvidia").isdigit() and p.is_char_device()
    )
    errors = gpu_access(nodes)
    mask = "set" if "CUDA_VISIBLE_DEVICES" in os.environ else "unset"
    if len(nodes) - len(errors) < required:
        hint = (
            "Check device permissions, PVE bind mounts, LXC cgroup rules and ct_instance_nvidia_gpus. "
            "Automatic passthrough defaults to GPU 0 and 1 only. "
            "A custom ct_instance_nvidia_passthrough_block overrides this selection."
        )
    else:
        hint = "Check CUDA_VISIBLE_DEVICES, device permissions, LXC cgroup rules and driver access."
    sys.exit(
        f"Qwen4 parallelism requires {required} GPUs (TP={tp}, PP={pp}), but torch sees {visible} in this CT. "
        f"GPU nodes in /dev: {', '.join(p.name for p in nodes) or 'none'}. "
        f"Device open errors: {', '.join(errors) or 'none'}. CUDA_VISIBLE_DEVICES is {mask}. {hint}"
    )

headroom_mib = int(sys.argv[4])
if headroom_mib:
    utilization = float(sys.argv[3])
    mib = 1024**2
    shortfalls = []
    for device in range(required):
        free, total = torch.cuda.mem_get_info(device)
        minimum = math.ceil(total * utilization) + headroom_mib * mib
        if free < minimum:
            shortfalls.append(f"GPU {device}: {free // mib} MiB free, {math.ceil(minimum / mib)} MiB required")
    if shortfalls:
        sys.exit(
            f"Insufficient VRAM for Qwen4 ({utilization:.1%} of each GPU plus {headroom_mib} MiB headroom). "
            + ". ".join(shortfalls)
        )
