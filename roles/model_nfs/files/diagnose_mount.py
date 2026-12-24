"""Return only an audit verdict. Never forward the kernel log to the controller."""

from pathlib import Path
import re
import subprocess
import sys


def current_profile():
    for name in ("/proc/self/attr/apparmor/current", "/proc/self/attr/current"):
        try:
            label = Path(name).read_text().strip("\x00\n").split(" (")[0]
            return label.split("//&")[0]
        except OSError:
            continue
    return ""


def denied(line, profile, target, source):
    fields = dict(re.findall(r'\b(\w+)="([^"]*)"', line))
    return (fields.get("apparmor") == "DENIED" and fields.get("operation") == "mount"
            and fields.get("fstype") in ("nfs", "nfs4")
            and fields.get("profile") == profile and profile.startswith("lxc-")
            and fields.get("name", "").rstrip("/") == target and fields.get("srcname") == source)


def diagnose(since, target, source):
    profile = current_profile()
    if not profile.startswith("lxc-"):
        return "unconfirmed"
    try:
        log = subprocess.run(["dmesg", "--color=never", "--since", "@" + since],
                             capture_output=True, text=True, errors="replace", timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    if any(denied(line, profile, target, source) for line in log.stdout.splitlines()):
        return "denied"
    return "unconfirmed"


if __name__ == "__main__":
    print(diagnose(*sys.argv[1:]))
