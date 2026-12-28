"""Exercise Merlin policy, rendered commands and snapshot checks without CUDA."""

import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / 'roles/ct_runtime_merlin'
EXAMPLE = ROOT / 'examples/merlin/nemochonk-nano-512k.yml'
INSPECT = runpy.run_path(str(ROLE / 'files/snapshot.py'))['inspect']
PREPARE = runpy.run_path(str(ROLE / 'files/install.py'))['prepare']


class InstallerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tree = self.root / 'checkout'
        self.venv = self.tree / 'venv'
        self.venv.mkdir(parents=True)
        self.cfg = self.venv / 'pyvenv.cfg'
        self.cfg.write_text('uv = 0.11.29\n')

    def test_recovery_preserves_each_attempt_and_cache(self):
        cache = self.root / '.cache/uv'
        cache.mkdir(parents=True)
        (cache / 'wheel').write_text('cached')
        with self.assertRaisesRegex(ValueError, 'Existing venv'):
            PREPARE(self.tree, False)
        original = self.cfg.stat().st_ino
        PREPARE(self.tree, True)
        self.assertFalse(self.venv.exists())
        saved, = self.root.glob('.partial-*/venv/pyvenv.cfg')
        self.assertEqual(saved.stat().st_ino, original)
        PREPARE(self.tree, False)
        self.venv.mkdir()
        self.cfg.write_text('uv = 0.11.29\n')
        PREPARE(self.tree, True)
        self.assertEqual(len(list(self.root.glob('.partial-*/venv'))), 2)
        self.assertEqual((cache / 'wheel').read_text(), 'cached')

    def test_never_move_an_installed_unknown_or_linked_environment(self):
        for path in ('.build-source', '.build-products', '.build-products.sha256',
                     '.merlin-runtime-access', 'venv/bin/merlin', 'venv/bin/vllm'):
            marker = self.tree / path
            marker.parent.mkdir(exist_ok=True)
            marker.touch()
            with self.subTest(path=path), self.assertRaises(ValueError):
                PREPARE(self.tree, True)
            marker.unlink()
        self.cfg.write_text('home = /usr/bin\n')
        with self.assertRaises(ValueError):
            PREPARE(self.tree, True)
        other = self.root / 'other'
        self.venv.rename(other)
        (other / 'pyvenv.cfg').write_text('uv = 0.11.29\n')
        self.venv.symlink_to(other)
        with self.assertRaises(ValueError):
            PREPARE(self.tree, True)
        self.assertFalse(list(self.root.glob('.partial-*')))


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mount = Path(tmp.name).resolve()
        self.model = self.mount / 'snapshot'
        self.model.mkdir()
        self.file = self.model / 'params.json'
        self.file.write_bytes(b'{}')
        self.files = [dict(name='params.json', size=2, sha256=hashlib.sha256(b'{}').hexdigest())]

    def inspect(self, verify=True, download=False):
        stat = Path.stat

        def mount_stat(path, **kwargs):
            value = stat(path, **kwargs)
            if path == self.mount:
                return os.stat_result((*value[:2], value.st_dev + 1, *value[3:]))
            return value

        with patch.object(Path, 'is_mount', lambda path: path == self.mount), patch.object(Path, 'stat', mount_stat):
            return INSPECT(self.mount, self.model, self.files, verify, download, 0)

    def test_verify_only_and_hash_opt_out(self):
        self.assertEqual(self.inspect(), [])
        self.file.write_bytes(b'[]')
        with self.assertRaisesRegex(ValueError, 'params.json'):
            self.inspect()
        self.assertEqual(self.inspect(verify=False), [])
        self.file.write_bytes(b'x')
        with self.assertRaisesRegex(ValueError, 'params.json'):
            self.inspect(verify=False)
        with patch('subprocess.check_output', return_value='nfs4\n'):
            with self.assertRaisesRegex(ValueError, 'local model storage'):
                self.inspect(download=True)
        with patch('subprocess.check_output', return_value='ext4\n'):
            self.assertEqual(self.inspect(download=True), self.files)

    def test_missing_mount_links_and_unexpected_files(self):
        with self.assertRaisesRegex(ValueError, 'separate model filesystem'):
            INSPECT(self.mount, self.model, self.files, False, False, 0)
        extra = self.model / 'extra.safetensors'
        extra.touch()
        with self.assertRaisesRegex(ValueError, 'Unexpected'):
            self.inspect()
        extra.unlink()
        self.file.unlink()
        self.file.symlink_to(self.mount / 'outside')
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            self.inspect(verify=False)

    def test_official_runtime_files_match_strata_pins(self):
        pins = yaml.safe_load((ROOT / 'roles/ct_runtime_strata/vars/main.yml').read_text())
        manifest = json.loads((ROLE / 'files/nemochonk.json').read_text())
        self.assertEqual(manifest, pins['ct_runtime_strata_nemochonk_files'])
        self.assertEqual(len(manifest), 7)


class MerlinRoleTests(unittest.TestCase):
    def render(self, overrides, ok=True, probe=False, expected_dns=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            link = root / 'ansible_collections/ktooi/pve_inference'
            link.parent.mkdir(parents=True)
            link.symlink_to(ROOT)
            unit = root / 'merlin.service'
            values = yaml.safe_load(EXAMPLE.read_text())
            values.update(ansible_python_interpreter=sys.executable, ansible_facts={
                'architecture': 'x86_64', 'distribution': 'Debian', 'distribution_major_version': '13'})
            values.update(overrides)
            tasks = [
                {'ansible.builtin.include_role': dict(name='ktooi.pve_inference.ct_runtime_merlin',
                                                      tasks_from='settings', public=True)},
                {'ansible.builtin.template': dict(src=str(ROLE / 'templates/merlin.service.j2'), dest=str(unit))},
            ]
            if expected_dns is not None:
                tasks.append({'ansible.builtin.assert': {
                    'that': 'ct_runtime_merlin_install_dns_env == expected_dns'}})
                values['expected_dns'] = expected_dns
            if probe:
                tasks.append({'ansible.builtin.include_role': dict(name='ktooi.pve_inference.ct_runtime_merlin',
                                                                   tasks_from='readiness')})
            play = root / 'test.yml'
            play.write_text(yaml.safe_dump([dict(hosts='localhost', gather_facts=False, tasks=tasks)]))
            result = subprocess.run(['ansible-playbook', '-c', 'local', '-i', 'localhost,', str(play),
                                     '-e', json.dumps(values)], text=True, capture_output=True, timeout=90,
                                    env=dict(os.environ, ANSIBLE_COLLECTIONS_PATH=tmp, ANSIBLE_HOME=str(root / 'home')))
            self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
            if ok:
                return unit.read_text()
            self.assertEqual(unit.exists(), probe)

    def test_authenticated_readiness_and_empty_response(self):
        token = 'example-only-secret'
        calls = []

        class API(BaseHTTPRequestHandler):
            def send_json(self, status, body):
                calls.append((self.path, status))
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def do_GET(self):
                if self.path == '/health':
                    return self.send_json(200, {})
                if self.headers.get('Authorization') != 'Bearer ' + token:
                    return self.send_json(401, {})
                self.send_json(200, dict(data=[dict(id='nemochonk-nano', max_model_len=524288)]))

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if self.headers.get('Authorization') != 'Bearer ' + token or body['model'] != 'nemochonk-nano':
                    return self.send_json(401, {})
                self.send_json(200, dict(choices=[dict(message=dict(content=self.server.answer))]))

        with HTTPServer(('127.0.0.1', 0), API) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for answer in ('OK', ''):
                    server.answer = answer
                    calls.clear()
                    self.render(dict(ct_runtime_merlin_api_key=token, ct_runtime_merlin_port=server.server_port,
                                     ct_runtime_merlin_readiness_retries=1), ok=bool(answer), probe=True)
                    self.assertEqual(calls, [('/health', 200), ('/v1/models', 401),
                                             ('/v1/models', 200), ('/v1/chat/completions', 200)])
            finally:
                server.shutdown()

    def test_default_command_and_storage_order(self):
        unit = self.render({})
        command = shlex.split(next(line.split('=', 1)[1] for line in unit.splitlines() if line.startswith('ExecStart=')))
        self.assertEqual(command[1:3], ['serve', 'nemochonk'])
        self.assertIn('nemochonk-pp2tp2-3090-nop2p', command)
        self.assertIn('MAXLEN=524288 SEQS=4 CHUNK=4096', unit)
        self.assertIn('GPUS=0,1,2,3', unit)
        self.assertIn('P2P=off', unit)
        self.assertIn('User=merlin\n', unit)
        self.assertIn('UnsetEnvironment=VLLM_API_KEY', unit)
        self.assertNotIn('UV_CONCURRENT_DOWNLOADS', unit)
        self.assertNotIn('UV_HTTP_TIMEOUT', unit)
        self.assertIn('-t nfs,nfs4 -O ro', unit)
        self.assertLess(unit.index('findmnt'), unit.index('snapshot.py'))
        self.assertLess(unit.index('snapshot.py'), unit.index('ExecStart='))
        self.assertLess(unit.index('cuda-link/check.cc'), unit.index('snapshot.py'))
        self.assertIn('Environment=LIBRARY_PATH=/etc/merlin/cuda-link:/usr/local/nvidia/lib64:/usr/local/nvidia/lib\n', unit)
        self.assertIn('Environment=LD_LIBRARY_PATH=/usr/local/nvidia/lib64:/usr/local/nvidia/lib\n', unit)

    @unittest.skipUnless(shutil.which('/usr/bin/c++') and sys.platform == 'linux', 'needs a Linux C++ linker')
    def test_flashinfer_driver_link_without_unversioned_system_library(self):
        main = (ROLE / 'tasks/main.yml').read_text()
        self.assertLess(main.index('cuda_link.yml'), main.index('model.yml'))
        _, files, probe = yaml.safe_load((ROLE / 'tasks/cuda_link.yml').read_text())
        self.assertEqual(probe['become_user'], 'merlin')
        self.assertEqual(probe['ansible.builtin.command']['argv'], '{{ ct_runtime_merlin_link_probe }}')
        self.assertEqual(probe['environment']['LIBRARY_PATH'], '{{ ct_runtime_merlin_library_path }}')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            driver = root / 'driver'
            driver.mkdir()
            for item in files['loop']:
                (root / item['name']).write_text(item['content'])
            unit = self.render(dict(ct_runtime_merlin_ld_library_path=str(driver)))
            self.assertIn(f'Environment=LIBRARY_PATH=/etc/merlin/cuda-link:{driver}\n', unit)
            command, = [line.split('=', 1)[1] for line in unit.splitlines()
                        if line.startswith('ExecStartPre=') and 'check.cc' in line]
            argv = shlex.split(command.replace('/etc/merlin/cuda-link', tmp))
            self.assertEqual(argv[-3:], ['-lcuda', '-o', '/dev/null'])
            # Use the real linker with only a versioned driver in the driver directory.
            for symbol in ['cuInit', 'missing_cuInit']:
                subprocess.run(['/usr/bin/c++', '-shared', '-fPIC', '-x', 'c++', '-',
                                '-o', str(driver / 'libcuda.so.1')],
                               input=f'extern "C" int {symbol}(unsigned int) {{ return 0; }}',
                               text=True, check=True)
                result = subprocess.run(argv, env=dict(os.environ, LIBRARY_PATH=f'{root}:{driver}'),
                                        text=True, capture_output=True)
                if symbol == 'cuInit':
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('cuInit', result.stderr)

    def test_explicit_p2p_and_external_listener(self):
        token = 'example-only-secret'
        unit = self.render(dict(ct_runtime_merlin_p2p=True, ct_runtime_merlin_api_key=token,
                                ct_runtime_merlin_bind_host='0.0.0.0'))
        self.assertIn('P2P=on', unit)
        self.assertIn('--profile nemochonk-pp2tp2-3090 --', unit)
        self.assertIn('EnvironmentFile=/etc/merlin/api.env', unit)
        self.assertNotIn(token, unit)

    def test_installer_dns_is_opt_in_and_not_in_the_service(self):
        self.render({}, expected_dns={})
        for mode, option in [('tcp', 'use-vc'), ('single-request-reopen', 'single-request-reopen')]:
            with self.subTest(mode=mode):
                unit = self.render(dict(ct_runtime_merlin_install_dns=mode), expected_dns={
                    'LOCALDOMAIN': '', 'RES_OPTIONS': option + ' timeout:2 attempts:2'})
                self.assertNotIn('RES_OPTIONS', unit)
                self.assertNotIn('LOCALDOMAIN', unit)

    def test_reject_unsafe_settings(self):
        for field, value in [('gpu_ids', [0, 0, 1, 2]), ('max_num_seqs', 9), ('context', 1048577),
                             ('uv_concurrent_downloads', 0), ('uv_http_timeout', -1),
                             ('recover_incomplete_venv', 'false'),
                             ('bind_host', '0.0.0.0'), ('model_dir', '/mnt/models/../private'),
                             ('install_dns', 'unknown'), ('api_key', 'example-only-secret\nOTHER=unsafe')]:
            with self.subTest(field=field):
                self.render({'ct_runtime_merlin_' + field: value}, ok=False)
        self.render(dict(ct_runtime_merlin_download_models=True,
                         ct_runtime_merlin_mirror_url='https://mirror.example.invalid/path'), ok=False)
