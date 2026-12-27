"""Exercise the startup probe and watchdog without a driver or system manager."""

import http.server
import importlib.util
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


FILES = Path(__file__).resolve().parents[1] / "roles/ct_runtime_supervision/files"
spec = importlib.util.spec_from_file_location("strata_watchdog", FILES / "watchdog.py")
watchdog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watchdog)


class CudaWaitTests(unittest.TestCase):
    def test_probe_retries_in_fresh_processes_and_times_out(self):
        # Run the installed script with a stand-in for libcuda. Only one card is initially visible.
        script = (FILES / "check_cuda.py").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "check_cuda.py"
            path.write_text("""
from pathlib import Path
import ctypes

class Driver:
    def cuInit(self, flags):
        return 0

    def cuDeviceGetCount(self, count):
        marker = Path(__file__).with_suffix(".ready")
        count._obj.value = 4 if marker.exists() else 1
        marker.touch()
        return 0

    def cuDeviceGet(self, device, index):
        device._obj.value = index
        return 0

    def cuDeviceGetAttribute(self, supported, attr, device):
        assert attr == 102 and device.value in (0, 3)
        supported._obj.value = 1
        return 0

ctypes.CDLL = lambda name: Driver()
""" + script)
            probe = [sys.executable, "-I", "-S", str(path), "--wait"]
            result = subprocess.run(probe + ["0", "1", "0", "3"], text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("device 3, but only 1 visible", result.stderr)
            path.with_suffix(".ready").unlink()
            result = subprocess.run(probe + ["15", "1", "0", "3", "--vmm"], text=True, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 0, result)
            self.assertIn("device 3, but only 1 visible", result.stdout)
            # Only Strata requires virtual memory management support.
            path.write_text(path.read_text().replace("supported._obj.value = 1", "supported._obj.value = 0"))
            for extra, success in [([], True), (["--vmm"], False)]:
                result = subprocess.run(probe + ["0", "1", "0"] + extra, text=True, capture_output=True)
                self.assertEqual(result.returncode == 0, success, result)
                if not success:
                    self.assertIn("virtual memory management", result.stderr)
            path.write_text("import ctypes, time\nctypes.CDLL = lambda name: time.sleep(30)\n" + script)
            result = subprocess.run(probe + ["1", "5", "1", "3"], text=True, capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unavailable after 1s", result.stdout)


class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.calls.append((self.path, self.headers.get("Authorization")))
        self.send_response(self.server.status)
        self.end_headers()
        self.wfile.write(json.dumps(self.server.body).encode())

    def log_message(self, *_):
        pass


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.counter = Path(tmp.name) / "failures"
        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Health)
        self.http.body = dict(status="ok", model="model", family="qwen4", service="strata", loaded=False)
        self.http.status = 200
        self.http.calls = []
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, watchdog.deadline_expired))
        self.show = self.enterContext(patch.object(watchdog.subprocess, "check_output"))
        self.restart = self.enterContext(patch.object(watchdog.subprocess, "run"))
        self.enterContext(patch.object(watchdog.time, "monotonic_ns", return_value=1_000_000_000_000))
        self.show.return_value = self.running(100)

    @staticmethod
    def running(since):
        return f"ActiveState=active\nSubState=running\nActiveEnterTimestampMonotonic={since * 10**6}\n"

    def tick(self, threshold=2, family="qwen4", server="python"):
        watchdog.check("test.service", "127.0.0.1", self.http.server_port, 5, threshold, 600,
                       self.counter, "strata", family, "model", server)

    def test_unloaded_engine_and_http_503_recover_only_after_consecutive_failures(self):
        self.tick()
        self.http.body["loaded"] = True
        self.tick()
        self.assertFalse(self.counter.exists())
        self.http.status = 503
        self.tick()
        self.restart.assert_not_called()
        self.tick()
        self.restart.assert_called_once_with(
            ["/usr/bin/systemctl", "--no-block", "--job-mode=fail", "try-restart", "test.service"],
            check=True, timeout=5)
        self.assertEqual(self.http.calls, [("/health", None)] * 4)
        self.assertFalse(self.counter.exists())

    def test_skip_startup_manual_stop_rate_limit_and_new_activations(self):
        for state in (self.running(500), "ActiveState=inactive", "ActiveState=failed", "ActiveState=activating"):
            self.show.return_value = state
            self.tick(threshold=1)
        self.assertFalse(self.http.calls)
        self.show.side_effect = [self.running(100), self.running(101), self.running(101), "ActiveState=inactive",
                                 self.running(102), self.running(103)]
        self.tick()
        self.tick()
        self.assertEqual(self.counter.read_text(), "101000000 1\n")
        self.tick()
        self.tick(threshold=1)
        self.restart.assert_not_called()

    def test_native_and_authenticated_nano_health(self):
        self.http.body.update(family="nemochonk", loaded=True, api_key=True)
        self.tick(1, "nemochonk")
        self.http.body = dict(status="ok", arch="nemochonk", model="model")
        self.tick(1, "nemochonk", "native")
        with patch.object(watchdog.http.client.HTTPConnection, "request"), \
                patch.object(watchdog.http.client.HTTPConnection, "getresponse", side_effect=TimeoutError):
            self.tick(1, "nemochonk", "native")
            self.restart.assert_not_called()
            self.tick(1, "nemochonk", "python")
            self.restart.assert_called_once()
        self.restart.reset_mock()
        with patch.object(watchdog.http.client.HTTPConnection, "request", side_effect=TimeoutError):
            self.tick(1, "nemochonk", "native")
            self.restart.assert_called_once()

    def test_wrong_model_and_redirect_are_unhealthy(self):
        self.http.body.update(loaded=True, model="other")
        self.tick()
        self.http.status = 302
        self.tick()
        self.assertEqual(self.http.calls, [("/health", None)] * 2)
        self.restart.assert_called_once()
