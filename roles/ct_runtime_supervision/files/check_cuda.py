"""Probe the CUDA driver in the service account without creating a GPU context."""

import ctypes
from pathlib import Path
import subprocess
import sys
import time


def wait_for_gpus(timeout, interval, devices):
    # CUDA can cache initialization errors. Retry in a fresh process each time.
    command = [sys.executable, "-I", "-S", __file__, *devices]
    if require_vmm:
        command.append("--vmm")
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            result = subprocess.run(command, timeout=remaining, stderr=subprocess.STDOUT)
        except subprocess.TimeoutExpired:
            break
        if result.returncode == 0:
            return
        time.sleep(min(interval, max(0, deadline - time.monotonic())))
    print(f"CUDA devices {', '.join(devices)} unavailable after {timeout}s. Check host GPUs and CT mounts.", flush=True)
    sys.exit(1)


require_vmm = sys.argv[-1:] == ["--vmm"]
if require_vmm:
    sys.argv.pop()

if sys.argv[1:2] == ["--wait"]:
    seconds, delay = map(int, sys.argv[2:4])
    if seconds:
        wait_for_gpus(seconds, delay, sys.argv[4:])
        sys.exit(0)
    del sys.argv[1:4]


def unavailable(message):
    placeholders = sorted(p.name for p in Path("/dev").glob("nvidia*") if p.is_file())
    if placeholders:
        message += " Regular files instead of NVIDIA device nodes: " + ", ".join(placeholders) + "."
    sys.exit(message)


try:
    cuda = ctypes.CDLL("libcuda.so.1")
except OSError as exc:
    sys.exit(f"Cannot load the NVIDIA driver library in this CT: {exc}")


def check(status):
    if status:
        unavailable(f"CUDA error {status}. Check the NVIDIA driver, LXC cgroups, mounts and service permissions.")


check(cuda.cuInit(0))
count = ctypes.c_int()
check(cuda.cuDeviceGetCount(ctypes.byref(count)))
for ordinal in map(int, sys.argv[1:]):
    if not 0 <= ordinal < count.value:
        unavailable(f"Requested CUDA device {ordinal}, but only {count.value} visible. Check CT passthrough.")
    device = ctypes.c_int()
    check(cuda.cuDeviceGet(ctypes.byref(device), ordinal))
    if not require_vmm:
        continue
    supported = ctypes.c_int()
    # CU_DEVICE_ATTRIBUTE_VIRTUAL_ADDRESS_MANAGEMENT_SUPPORTED
    check(cuda.cuDeviceGetAttribute(ctypes.byref(supported), 102, device))
    if not supported.value:
        sys.exit(f"CUDA device {ordinal} lacks virtual memory management for KV allocation.")
