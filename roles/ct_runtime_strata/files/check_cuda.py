"""Probe the CUDA driver in the service account without creating a GPU context."""

import ctypes
import sys

try:
    cuda = ctypes.CDLL("libcuda.so.1")
except OSError as exc:
    sys.exit(f"Cannot load the NVIDIA driver library in this CT: {exc}")


def check(status):
    if status:
        sys.exit(f"CUDA error {status}. Check the NVIDIA driver, LXC cgroups, mounts and service permissions.")


check(cuda.cuInit(0))
count = ctypes.c_int()
check(cuda.cuDeviceGetCount(ctypes.byref(count)))
for ordinal in map(int, sys.argv[1:]):
    if not 0 <= ordinal < count.value:
        sys.exit(f"Requested CUDA device {ordinal}, but only {count.value} visible. Check CT passthrough.")
    device = ctypes.c_int()
    check(cuda.cuDeviceGet(ctypes.byref(device), ordinal))
    supported = ctypes.c_int()
    # CU_DEVICE_ATTRIBUTE_VIRTUAL_ADDRESS_MANAGEMENT_SUPPORTED
    check(cuda.cuDeviceGetAttribute(ctypes.byref(supported), 102, device))
    if not supported.value:
        sys.exit(f"CUDA device {ordinal} lacks virtual memory management for KV allocation.")
