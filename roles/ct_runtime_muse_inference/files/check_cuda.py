"""Probe the wheel prerequisites as the Muse service account, without PyTorch."""

import ctypes
import platform
import sys


def check_cuda(driver):
    def call(function, *args):
        status = function(*args)
        if status:
            sys.exit(f"{function.__name__} failed ({status}). Check CT GPU permissions and driver mounts.")

    version = ctypes.c_int()
    call(driver.cuInit, 0)
    call(driver.cuDriverGetVersion, ctypes.byref(version))
    if version.value < 13020:
        sys.exit(f"Muse requires a CUDA 13.2 capable driver (found {version.value}).")
    device = ctypes.c_int()
    call(driver.cuDeviceGet, ctypes.byref(device), 0)
    major, minor = ctypes.c_int(), ctypes.c_int()
    call(driver.cuDeviceComputeCapability, ctypes.byref(major), ctypes.byref(minor), device)
    print(major.value * 10 + minor.value)


if __name__ == '__main__':
    libc, version = platform.libc_ver()
    if sys.version_info < (3, 11) or libc != 'glibc' or tuple(map(int, version.split('.'))) < (2, 34):
        sys.exit("Muse requires Python 3.11+ and glibc 2.34+.")
    try:
        check_cuda(ctypes.CDLL('libcuda.so.1'))
    except OSError as error:
        sys.exit(f"Cannot load the NVIDIA driver inside the CT: {error}")
