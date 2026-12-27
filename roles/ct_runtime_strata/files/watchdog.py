"""Run one Strata engine health check from the systemd timer."""

import http.client
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def running_since(unit):
    # Use the same monotonic clock as systemd, independent of wall clock changes.
    output = subprocess.check_output(
        ["/usr/bin/systemctl", "show", "--property=ActiveState,SubState,ActiveEnterTimestampMonotonic", unit],
        text=True, timeout=5,
    )
    props = dict(line.split("=", 1) for line in output.splitlines())
    if props.get("ActiveState") == "active" and props.get("SubState") == "running":
        return int(props["ActiveEnterTimestampMonotonic"]) or None
    return None


def deadline_expired(signum, frame):
    raise TimeoutError


def probe(host, port, timeout, family, model, server):
    # Bound the entire check, including DNS. Never follow redirects or HTTP proxies.
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    sent = False
    signal.alarm(timeout)
    try:
        connection.request("GET", "/health")
        sent = True
        with connection.getresponse() as response:
            if response.status != 200:
                return f"HTTP {response.status}"
            body = json.loads(response.read(4096))
            if not isinstance(body, dict) or body.get("status") != "ok":
                return "unexpected worker status"
            if body.get("model") != model:
                return "unexpected model"
            if server == "python":
                if body.get("service") != "strata" or body.get("family") != family or body.get("loaded") is not True:
                    return "engine unavailable"
            elif body.get("arch") != family:
                return "unexpected engine"
    except TimeoutError:
        # Nano's standalone HTTP loop cannot answer while generating a long reply.
        if server == "native" and sent:
            return None
        return "timeout"
    except (OSError, ValueError, RecursionError, http.client.HTTPException) as exc:
        # Do not log response content, request headers or exception details.
        return type(exc).__name__
    finally:
        signal.alarm(0)
        connection.close()
    return None


def check(unit, host, port, timeout, threshold, grace, family, model, server, counter):
    start = running_since(unit)
    if start is None or time.monotonic_ns() // 1000 - start < grace * 1_000_000:
        counter.unlink(missing_ok=True)
        return

    error = probe(host, port, timeout, family, model, server)
    if not error:
        if counter.exists():
            counter.unlink()
            print(f"{unit} /health recovered")
        return

    try:
        previous, failures = map(int, counter.read_text().split())
    except (FileNotFoundError, ValueError):
        previous, failures = None, 0
    failures = failures + 1 if previous == start else 1
    print(f"{unit} /health failed ({error}), consecutive failures: {failures}/{threshold}", flush=True)
    if failures < threshold:
        counter.write_text(f"{start} {failures}\n")
        return

    counter.unlink(missing_ok=True)
    # Respect manual stops and deployments, including jobs queued during the probe.
    if running_since(unit) == start:
        subprocess.run(
            ["/usr/bin/systemctl", "--no-block", "--job-mode=fail", "try-restart", unit],
            check=True, timeout=5,
        )
        print(f"Requested restart of {unit} after repeated worker health failures")


if __name__ == "__main__":
    signal.signal(signal.SIGALRM, deadline_expired)
    check(sys.argv[1], sys.argv[2], *map(int, sys.argv[3:7]), *sys.argv[7:], Path(os.environ["RUNTIME_DIRECTORY"]) / "failures")
