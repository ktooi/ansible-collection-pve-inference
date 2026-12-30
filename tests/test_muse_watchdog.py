"""Exercise the timer's real /health probe without running a system manager."""

import http.server
import importlib.util
import os
from pathlib import Path
import signal
import tempfile
import threading
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'roles/ct_runtime_supervision/files/watchdog.py'
spec = importlib.util.spec_from_file_location('watchdog', SCRIPT)
watchdog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watchdog)


class HealthHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.paths.append(self.path)
        if self.server.status is None:
            self.server.release.wait(3)
            return
        self.send_response(self.server.status)
        if self.server.status == 302:
            self.send_header('Location', '/other')
        self.end_headers()
        self.wfile.write(self.server.body)

    def log_message(self, *args):
        pass


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.counter = Path(root.name) / 'failures'
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), HealthHandler)
        self.server.status = 503
        self.server.body = b'{"status":"unavailable"}'
        self.server.paths = []
        self.server.release = threading.Event()
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.release.set)
        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, watchdog.deadline_expired))
        self.show = self.enterContext(patch.object(watchdog.subprocess, 'check_output'))
        self.restart = self.enterContext(patch.object(watchdog.subprocess, 'run'))
        self.enterContext(patch.object(watchdog.time, 'monotonic_ns', return_value=400_000_000_000))
        self.show.return_value = self.running(100)

    @staticmethod
    def running(seconds):
        return f'ActiveState=active\nSubState=running\nActiveEnterTimestampMonotonic={seconds * 1_000_000}\n'

    def tick(self, threshold=3, grace=300):
        watchdog.check('custom.service', '127.0.0.1', self.server.server_port, 1, threshold, grace, self.counter)

    def test_shared_health_profiles(self):
        for profile, endpoint, good, bad in [
            ('chonkcpp', '/health', b'{"status":"ok"}', b'{"status":"loading"}'),
            ('sdcpp', '/sdcpp/v1/models/status', b'{"state":"configured"}', b'{"state":"empty"}'),
            ('sdcpp', '/sdcpp/v1/models/status', b'{"state":"ready"}', b'{"state":"loading"}'),
            ('ollama', '/api/version', b'{"version":"1.0"}', b'{}'),
            ('vllm', '/health', b'', None),
            ('sglang', '/health', b'', None),
            ('tgi', '/health', b'', None),
        ]:
            with self.subTest(profile=profile):
                self.server.status, self.server.body = 200, good
                args = ('custom.service', '127.0.0.1', self.server.server_port, 1, 1, 0, self.counter, profile)
                watchdog.check(*args)
                self.restart.assert_not_called()
                self.server.status, self.server.body = (503, b'') if bad is None else (200, bad)
                watchdog.check(*args)
                self.restart.assert_called_once()
                self.restart.reset_mock()
                self.assertEqual(self.server.paths[-2:], [endpoint, endpoint])

    def test_worker_failure_restarts_only_after_three_consecutive_errors(self):
        self.tick()
        self.tick()
        self.restart.assert_not_called()
        self.server.status = 200
        self.server.body = b'{"status":"ok"}'
        self.tick()
        self.assertFalse(self.counter.exists())
        self.server.status = 503
        self.tick()
        self.tick()
        self.restart.assert_not_called()
        self.tick()
        self.restart.assert_called_once_with(
            ['/usr/bin/systemctl', '--no-block', '--job-mode=fail', 'try-restart', 'custom.service'],
            check=True, timeout=5)
        self.assertFalse(self.counter.exists())
        self.assertEqual(self.server.paths, ['/health'] * 6)

    def test_startup_grace_and_stopped_services_skip_probes(self):
        for status in [self.running(101), 'ActiveState=inactive\nSubState=dead',
                       'ActiveState=failed\nSubState=failed', 'ActiveState=activating\nSubState=auto-restart']:
            self.show.return_value = status
            self.counter.write_text('100000000 2')
            self.tick()
            self.assertFalse(self.counter.exists())
        self.assertEqual(self.server.paths, [])
        self.restart.assert_not_called()

    def test_failures_do_not_carry_over_to_a_new_activation(self):
        self.tick()
        self.tick()
        self.show.return_value = self.running(399)
        self.tick(grace=0)
        self.restart.assert_not_called()
        self.assertEqual(self.counter.read_text().split(), ['399000000', '1'])

    def test_stop_or_redeployment_during_probe_cancels_restart(self):
        for after in ['ActiveState=deactivating\nSubState=stop-sigterm', self.running(400)]:
            self.show.side_effect = [self.running(100), after]
            self.tick(threshold=1)
        self.restart.assert_not_called()

    def test_bad_status_malformed_json_redirect_and_timeout_are_failures(self):
        with patch.dict(os.environ, {'http_proxy': 'http://127.0.0.1:1', 'no_proxy': ''}):
            for code, body in [(200, b'{"status":"unavailable"}'), (200, b'bad'), (302, b''), (None, b'')]:
                self.server.status, self.server.body = code, body
                self.tick(threshold=4)
        self.assertEqual(self.server.paths, ['/health'] * 4)
        self.restart.assert_called_once()
