"""Check the installed vLLM build without loading Qwen4 weights."""

import math
import os
import sys
from pathlib import Path

import torch
from vllm.model_executor.models.registry import ModelRegistry
from vllm.reasoning import ReasoningParserManager
from vllm.tool_parsers import ToolParserManager


if "Qwen4MoeForConditionalGeneration" not in ModelRegistry.get_supported_archs():
    sys.exit("This vLLM build lacks Qwen4MoeForConditionalGeneration. Install a Qwen4-capable build.")
if "qwen4" not in ReasoningParserManager.list_registered() or "qwen4" not in ToolParserManager.list_registered():
    sys.exit("This vLLM build lacks the Qwen4 reasoning or tool parser.")

tp, pp = map(int, sys.argv[1:3])
required = tp * pp
visible = torch.cuda.device_count()
if visible < required:
    nodes = sorted(
        p.name for p in Path("/dev").glob("nvidia[0-9]*")
        if p.name.removeprefix("nvidia").isdigit() and p.is_char_device()
    )
    mask = "set" if "CUDA_VISIBLE_DEVICES" in os.environ else "unset"
    if len(nodes) < required:
        hint = (
            "Check the PVE host and ct_instance_nvidia_gpus in the CT definition. "
            "Automatic passthrough defaults to GPU 0 and 1 only. "
            "A custom ct_instance_nvidia_passthrough_block overrides this selection."
        )
    else:
        hint = "Check CUDA_VISIBLE_DEVICES, device permissions, LXC cgroup rules and driver access."
    sys.exit(
        f"Qwen4 parallelism requires {required} GPUs (TP={tp}, PP={pp}), but torch sees {visible} in this CT. "
        f"GPU nodes in /dev: {', '.join(nodes) or 'none'}. CUDA_VISIBLE_DEVICES is {mask}. {hint}"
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
