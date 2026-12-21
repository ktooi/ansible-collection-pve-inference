"""Check the installed vLLM build without loading Qwen4 weights."""

import math
import sys

import torch
from vllm.model_executor.models.registry import ModelRegistry
from vllm.reasoning import ReasoningParserManager
from vllm.tool_parsers import ToolParserManager


if "Qwen4MoeForConditionalGeneration" not in ModelRegistry.get_supported_archs():
    sys.exit("This vLLM build lacks Qwen4MoeForConditionalGeneration. Install a Qwen4-capable build.")
if "qwen4" not in ReasoningParserManager.list_registered() or "qwen4" not in ToolParserManager.list_registered():
    sys.exit("This vLLM build lacks the Qwen4 reasoning or tool parser.")

required = int(sys.argv[1]) * int(sys.argv[2])
visible = torch.cuda.device_count()
if visible < required:
    sys.exit(f"Qwen4 parallelism requires {required} GPUs, but torch sees {visible} in this CT.")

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
