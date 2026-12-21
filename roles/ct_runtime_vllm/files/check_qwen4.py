"""Check the installed vLLM build without loading Qwen4 weights."""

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
