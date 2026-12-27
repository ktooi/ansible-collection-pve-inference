"""Exercise Muse role logic locally. No CT, GPU, Hub or systemd is required."""

import ctypes
import functools
import grp
import hashlib
import http.client
import http.server
import runpy
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from unittest.mock import Mock, patch

import yaml


ROOT = Path(__file__).resolve().parents[1]
ROLE = 'ct_runtime_muse_inference'
DNS_ERROR = ('The cached snapshot is incomplete: 2 file(s) are missing. '
             'The Hub could not be reached (ConnectError: [Errno -3] Temporary failure in name resolution).')
REFUSED = ('The cached snapshot is incomplete: 2 file(s) are missing. '
           'The Hub could not be reached (ConnectError: [Errno 111] Connection refused).')
XET_SEND_ERROR = ('RuntimeError: Task error: File reconstruction error: CAS Client Error: '
                  'Request middleware error: error sending request for url '
                  '(https://cas-server.xethub.hf.co/reconstruction/fixture)')


class MuseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='muse-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        collection = self.root / 'collections/ansible_collections/ktooi/pve_inference'
        collection.mkdir(parents=True)
        (collection / 'plugins').symlink_to(ROOT / 'plugins')
        (collection / 'roles').mkdir()
        (collection / 'roles/ct_model_artifacts').symlink_to(ROOT / 'roles/ct_model_artifacts')
        self.role = collection / 'roles' / ROLE
        shutil.copytree(ROOT / 'roles' / ROLE, self.role)
        self.supervision = collection / 'roles/ct_runtime_supervision'
        shutil.copytree(ROOT / 'roles/ct_runtime_supervision', self.supervision)
        self.home = self.root / 'home'
        self.config = self.root / 'etc'
        self.venv = self.root / 'venv'
        (self.venv / 'bin').mkdir(parents=True)
        (self.venv / 'bin/python').symlink_to(sys.executable)
        self.binary = self.venv / 'bin/muse-inference'
        self.pull_errors = self.binary.parent / 'pull-errors.json'
        self.pull_log = self.binary.parent / 'pulls.jsonl'
        self.binary.write_text(f'#!{sys.executable}\n' + """
import json, os, sys
from pathlib import Path
assert sys.argv[1] == 'pull'
assert os.environ['HF_HOME'] == os.environ['HOME'] + '/huggingface'
root = Path(__file__).parent
transport = os.getenv('HF_HUB_DISABLE_XET')
with (root / 'pulls.jsonl').open('a') as log:
    print(json.dumps([sys.argv[1:], transport, os.getenv('RES_OPTIONS'), bool(os.getenv('HF_TOKEN'))]), file=log)
errors = root / 'pull-errors.json'
if errors.exists():
    plan = json.loads(errors.read_text())
    error = plan.get('http' if transport == '1' else 'xet')
    if isinstance(error, list) and error:
        error = error.pop(0)
        errors.write_text(json.dumps(plan))
    if error:
        sys.exit(error)
selection = Path(os.environ['XDG_DATA_HOME']) / 'muse-inference/default-model'
selection.parent.mkdir(parents=True, exist_ok=True)
if selection.exists():
    print('Using downloaded model: model.pte')
print(os.environ.get('HF_TOKEN', ''))
selection.write_text(json.dumps(sys.argv[1:]))
""")
        self.binary.chmod(0o755)
        self.selection = self.home / '.local/share/muse-inference/default-model'
        self.unit = self.root / 'muse-inference.service'
        self.values = {
            'ansible_python_interpreter': sys.executable, 'ansible_become': False,
            'ansible_facts': {'distribution': 'Debian', 'distribution_major_version': '12',
                              'architecture': 'x86_64'},
            ROLE + '_home': str(self.home), ROLE + '_venv': str(self.venv),
            ROLE + '_config_dir': str(self.config), ROLE + '_check_ready': False,
            ROLE + '_readiness_retries': 1, ROLE + '_readiness_delay': 0,
        }
        # Keep file modules, notifications and templates. Redirect privileged operations.
        service = self.role / 'tasks/service.yml'
        tasks = yaml.safe_load(service.read_text())
        for task in tasks:
            if 'ansible.builtin.systemd_service' in task:
                task.pop('ansible.builtin.systemd_service')
                task['ansible.builtin.debug'] = {'msg': 'start'}
            for action in ['ansible.builtin.file', 'ansible.builtin.template', 'ansible.builtin.copy']:
                if action in task:
                    options = task[action]
                    options.pop('owner', None)
                    options.pop('group', None)
                    if options.get('src') == 'muse.service.j2':
                        options['dest'] = str(self.unit)
                    # Parse TOML directly in tests without requiring the Linux CUDA wheel.
                    options.pop('validate', None)
        service.write_text(yaml.safe_dump(tasks))
        handlers = self.role / 'handlers/main.yml'
        restart, = yaml.safe_load(handlers.read_text())
        self.assertEqual(restart.pop('ansible.builtin.systemd_service')['state'], 'restarted')
        restart['ansible.builtin.debug'] = {'msg': 'RESTART MUSE'}
        handlers.write_text(yaml.safe_dump([restart]))

        for name in ('startup', 'watchdog'):
            path = self.supervision / f'tasks/{name}.yml'
            tasks = yaml.safe_load(path.read_text().replace('/etc/systemd/system/', f'{self.root}/')
                                   .replace('/run/', f'{self.root}/run/'))
            for block in tasks:
                for task in block.get('block', [block]):
                    for action in ('ansible.builtin.copy', 'ansible.builtin.template', 'ansible.builtin.file'):
                        if action in task:
                            task[action].pop('owner', None)
                            task[action].pop('group', None)
                    if 'ansible.builtin.systemd_service' in task:
                        task['ansible.builtin.debug'] = {'msg': task.pop('ansible.builtin.systemd_service')}
            path.write_text(yaml.safe_dump(tasks))

    def play(self, *parts, success=True, check=False, **settings):
        tasks = [{'ansible.builtin.include_role': {
            'name': 'ktooi.pve_inference.' + ROLE, 'tasks_from': part,
        }} for part in parts]
        play = self.root / 'play.yml'
        play.write_text(yaml.safe_dump([{
            'hosts': 'localhost', 'gather_facts': False, 'tasks': tasks,
            'vars': {**self.values, **{ROLE + '_' + k: v for k, v in settings.items()}},
        }]))
        env = os.environ.copy()
        env.pop('HF_HUB_DISABLE_XET', None)
        env.pop('RES_OPTIONS', None)
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1,localhost'
        result = subprocess.run(
            ['ansible-playbook', '-i', 'localhost,', '-c', 'local', str(play)]
            + (['--check'] if check else []), capture_output=True, text=True, timeout=60,
            env=dict(env, ANSIBLE_HOME=str(self.root / 'ansible'),
                     ANSIBLE_COLLECTIONS_PATH=str(self.root / 'collections'),
                     ANSIBLE_NOCOLOR='1', ANSIBLE_INJECT_FACT_VARS='False'))
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0 if success else 2, output)
        return output

    def test_check_mode_and_invalid_settings_do_not_touch_the_guest(self):
        self.assertIn('changed=0', self.play('main', check=True))
        for values in [dict(port=65536), dict(concurrency=65), dict(version='latest'),
                       dict(evict_idle_sessions='false'), dict(inference_capacity_retries=-1),
                       dict(inference_capacity_retries=True),
                       dict(pip_timeout=0), dict(pip_retries=-1), dict(pip_resume_retries=True),
                       dict(pip_install_retries=-1), dict(pull_dns_retries=-1),
                       dict(pull_network_retries=-1), dict(pull_network_retries=True),
                       dict(resolver_options=False), dict(resolver_options='single-request-reopen\nBAD=1'),
                       dict(watchdog_enabled='false'), dict(watchdog_interval=0),
                       dict(watchdog_timeout=True), dict(watchdog_failure_threshold=0),
                       dict(watchdog_startup_grace_period=-1),
                       dict(pip_wheelhouse='https://invalid.example/wheels'),
                       dict(pip_wheelhouse='/opt/wheels/../untrusted'),
                       dict(dflash='false'), dict(variant='metal-int4-text'),
                       dict(local_vision=True), dict(local_vision='false'),
                       dict(local_model='/tmp/a.pte', variant='cuda-int4-text'),
                       dict(service_name='../other.service'), dict(environment={'HF_TOKEN': 'bad'}),
                       dict(local_model='/tmp/a.pte', artifacts=[{'checksum': 'bad'}])]:
            with self.subTest(values=values):
                self.play('main', check=True, success=False, **values)
        self.assertFalse(self.home.exists())
        self.assertFalse(self.config.exists())

    def test_watchdog_install_update_and_removal_do_not_restart_muse(self):
        parts = ('settings', 'service')
        options = dict(service_name='custom.service', bind_host='::', port=8100)
        timer = self.root / 'custom-watchdog.timer'
        service = self.root / 'custom-watchdog.service'
        script = self.config / 'watchdog.py'
        first = self.play(*parts, **options)
        self.assertIn('"state": "restarted"', first)
        self.assertIn('OnUnitInactiveSec=30s', timer.read_text())
        self.assertIn('custom.service ::1 8100', service.read_text())
        self.assertIn('5 3 300', service.read_text())
        self.assertEqual(script.stat().st_mode & 0o777, 0o600)
        if shutil.which('systemd-analyze'):
            # Use the user manager for an unprivileged syntax check in containers.
            subprocess.run(['systemd-analyze', '--user', 'verify', service, timer], check=True,
                           env=dict(os.environ, XDG_RUNTIME_DIR=str(self.root)))
        repeat = self.play(*parts, **options)
        self.assertIn('changed=0', repeat)
        self.assertNotIn('"state": "restarted"', repeat)
        changed = self.play(*parts, **options, watchdog_interval=12, watchdog_startup_grace_period=0)
        self.assertNotIn('RESTART MUSE', changed)
        self.assertIn('OnUnitInactiveSec=12s', timer.read_text())
        self.assertIn('5 3 0', service.read_text())
        removed = self.play(*parts, **options, watchdog_enabled=False)
        self.assertNotIn('RESTART MUSE', removed)
        self.assertIn('"state": "stopped"', removed)
        self.assertIn('"enabled": false', removed)
        self.assertFalse(any(p.exists() for p in (timer, service, script)))
        self.assertIn('changed=0', self.play(*parts, **options, watchdog_enabled=False))

    def test_idle_session_eviction_is_opt_in_and_reversible(self):
        launcher = self.config / 'serve_with_eviction.py'
        self.play('settings', 'service')
        self.assertFalse(launcher.exists())
        enabled = self.play('settings', 'service', evict_idle_sessions=True)
        self.assertEqual(enabled.count('RESTART MUSE'), 1)
        self.assertIn(f'ExecStart={self.venv}/bin/python -I {launcher} {self.config}/muse.toml', self.unit.read_text())
        self.assertEqual(launcher.stat().st_mode & 0o777, 0o640)
        self.assertIn('changed=0', self.play('settings', 'service', evict_idle_sessions=True))
        restored = self.play('settings', 'service', evict_idle_sessions=False)
        self.assertEqual(restored.count('RESTART MUSE'), 1)
        self.assertFalse(launcher.exists())
        self.assertIn(f'ExecStart={self.binary} serve --config', self.unit.read_text())

    def test_idle_session_launcher_uses_local_model_or_catalog_profile(self):
        config, download, runtime = Mock(), Mock(), Mock()
        runtime.resolve_model.side_effect = lambda path: path
        modules = {'muse_inference.config': config, 'muse_inference.download': download,
                   'muse_inference.runtime': runtime}
        with patch.dict(sys.modules, modules):
            launch = runpy.run_path(str(self.role / 'files/serve_with_eviction.py'))['main']
        config_path = self.config / 'muse.toml'
        config.config_overrides.return_value = {'model': '/models/local.pte'}
        launch(config_path)
        download.default_model.assert_not_called()
        runtime.serve.assert_called_once_with(Path('/models/local.pte'), config.load_settings.return_value,
                                              evict_idle_sessions=True)

        config.config_overrides.return_value = {'context': 131072}
        config.Settings.model_fields = {'tokenizer', 'context', 'dflash', 'dflash_draft'}
        selected = download.default_model.return_value
        selected.path = Path('/cache/model.pte')
        profile = {'tokenizer': 'tokenizers/glimmer_1_5', 'dflash': True}
        selected.model_dump.return_value = profile
        launch(config_path)
        selected.model_dump.assert_called_once_with(include={'tokenizer', 'context', 'dflash'}, exclude_none=True)
        config.load_settings.assert_called_with({'context': 131072}, model_defaults=profile)
        runtime.serve.assert_called_with(selected.path, config.load_settings.return_value, evict_idle_sessions=True)
        download.default_model.return_value = None
        with self.assertRaisesRegex(ValueError, 'No Muse model selected'):
            launch(config_path)

    def test_cached_pulls_preserve_selection_and_restart_on_variant_switch(self):
        options = dict(hf_token='private-fixture', variant='cuda-int4-text',
                       environment={'CUDA_VISIBLE_DEVICES': '1'})
        self.values.update(ct_runtime_launcher_context_length=4096,
                           ct_runtime_launcher_served_model_name='fixture')
        parts = ('settings', 'models', 'service')
        first = self.play(*parts, **options)
        self.assertEqual(first.count('RESTART MUSE'), 1, first)
        self.assertEqual(json.loads(self.selection.read_text()),
                         ['pull', 'glimmer_1_5', '--variant', 'cuda-int4-text'])
        config = tomllib.loads((self.config / 'muse.toml').read_text())
        self.assertNotIn('model', config)
        self.assertEqual((config['context'], config['model_id']), (4096, 'fixture'))
        self.assertNotIn('dflash', config['backends']['cuda'])
        env = (self.config / 'muse.env').read_text()
        self.assertIn('CUDA_VISIBLE_DEVICES="1"', env)
        self.assertIn(f'XDG_DATA_HOME="{self.home}/.local/share"', env)
        self.assertIn(f'ExecStart={self.binary} serve --config {self.config}/muse.toml', self.unit.read_text())
        self.assertNotIn('private-fixture', first + env + self.unit.read_text() + str(config))
        second = self.play(*parts, **options)
        self.assertIn('changed=0', second)
        self.assertNotIn('RESTART MUSE', second)
        options['variant'] = 'cuda-int4-text-vision'
        self.assertIn('RESTART MUSE', self.play(*parts, **options))

    def test_xet_body_failure_falls_back_once_and_keeps_selection_and_secrets(self):
        self.pull_errors.write_text(json.dumps({
            'xet': 'RuntimeError: Task error: File reconstruction error: CAS Client Error: '
                   'Format error: I/O error: error decoding response body',
        }))
        options = dict(variant='cuda-int4-text-vision', hf_token='private-fixture',
                       environment={'RES_OPTIONS': 'single-request-reopen'})
        result = self.play('settings', 'models', **options)
        argv = ['pull', 'glimmer_1_5', '--variant', 'cuda-int4-text-vision']
        self.assertEqual([json.loads(line) for line in self.pull_log.read_text().splitlines()],
                         [[argv, None, 'single-request-reopen', True],
                          [argv, '1', 'single-request-reopen', True]])
        self.assertNotIn('private-fixture', result)
        self.assertEqual(json.loads(self.selection.read_text()), argv)
        self.assertEqual(result.count('RESTART MUSE'), 1, result)
        options['environment']['HF_HUB_DISABLE_XET'] = '1'
        second = self.play('settings', 'models', **options)
        self.assertIn('changed=0', second)
        self.assertNotIn('RESTART MUSE', second)
        self.assertEqual(len(self.pull_log.read_text().splitlines()), 3)

    def test_xet_send_failure_switches_to_https_without_retrying_xet(self):
        self.pull_errors.write_text(json.dumps({'xet': 'Fetching 3 files\n' + XET_SEND_ERROR}))
        result = self.play('settings', 'models', variant='cuda-int4-text-vision')
        argv = ['pull', 'glimmer_1_5', '--variant', 'cuda-int4-text-vision']
        self.assertEqual([json.loads(line)[:2] for line in self.pull_log.read_text().splitlines()],
                         [[argv, None], [argv, '1']])
        self.assertEqual(json.loads(self.selection.read_text()), argv)
        self.assertEqual(result.count('RESTART MUSE'), 1, result)

    def test_dns_retry_preserves_http_environment_and_cached_selection(self):
        options = dict(variant='cuda-int4-text-vision', hf_token='private-fixture',
                       environment={'HF_HUB_DISABLE_XET': '1', 'RES_OPTIONS': 'single-request-reopen'})
        self.play('settings', 'models', **options)
        self.pull_log.write_text('')
        self.pull_errors.write_text(json.dumps({'http': [DNS_ERROR]}))
        result = self.play('settings', 'models', **options)
        argv = ['pull', 'glimmer_1_5', '--variant', 'cuda-int4-text-vision']
        self.assertEqual([json.loads(line) for line in self.pull_log.read_text().splitlines()],
                         [[argv, '1', 'single-request-reopen', True]] * 2)
        self.assertNotIn('private-fixture', result)
        self.assertIn('changed=0', result)
        self.assertNotIn('RESTART MUSE', result)

    def test_dns_retry_stays_on_https_after_xet_fallback(self):
        self.pull_errors.write_text(json.dumps({
            'xet': 'CAS Client Error: error decoding response body', 'http': [DNS_ERROR],
        }))
        result = self.play('settings', 'models')
        self.assertEqual([json.loads(line)[1] for line in self.pull_log.read_text().splitlines()],
                         [None, '1', '1'])
        self.assertEqual(result.count('RESTART MUSE'), 1, result)

    def test_refused_https_after_xet_failure_retries_only_https(self):
        self.pull_errors.write_text(json.dumps({'xet': XET_SEND_ERROR, 'http': [REFUSED]}))
        result = self.play('settings', 'models', variant='cuda-int4-text-vision',
                           hf_token='private-fixture', environment={'RES_OPTIONS': 'single-request-reopen'})
        argv = ['pull', 'glimmer_1_5', '--variant', 'cuda-int4-text-vision']
        self.assertEqual([json.loads(line) for line in self.pull_log.read_text().splitlines()],
                         [[argv, transport, 'single-request-reopen', True] for transport in [None, '1', '1']])
        self.assertNotIn('private-fixture', result)
        self.assertEqual(json.loads(self.selection.read_text()), argv)
        self.assertEqual(result.count('RESTART MUSE'), 1, result)

    def test_refusal_and_dns_share_one_limit_without_changing_selection(self):
        self.selection.parent.mkdir(parents=True)
        self.selection.write_text('prior selection')
        for retries, errors in [(0, [REFUSED]), (1, [DNS_ERROR, REFUSED])]:
            with self.subTest(retries=retries):
                self.pull_errors.write_text(json.dumps({'http': errors}))
                self.pull_log.write_text('')
                result = self.play('settings', 'models', success=False, pull_network_retries=retries,
                                   environment={'HF_HUB_DISABLE_XET': '1'})
                self.assertEqual(len(self.pull_log.read_text().splitlines()), retries + 1)
                self.assertIn('[Errno 111] Connection refused', result)
                self.assertEqual(self.selection.read_text(), 'prior selection')
                self.assertNotIn('RESTART MUSE', result)

    def test_persistent_dns_failure_exhausts_only_configured_retries(self):
        self.pull_errors.write_text(json.dumps({'xet': DNS_ERROR}))
        for retries in [0, 1]:
            with self.subTest(retries=retries):
                self.pull_log.write_text('')
                result = self.play('settings', 'models', success=False, pull_dns_retries=retries)
                self.assertEqual(len(self.pull_log.read_text().splitlines()), 1 + retries)
                self.assertIn('Temporary failure in name resolution', result)
                self.assertFalse(self.selection.exists())
                self.assertNotIn('RESTART MUSE', result)

    def test_pull_never_retries_auth_integrity_or_explicit_xet_failures(self):
        for error, environment in [
                ('401 Unauthorized', {}), ('Downloaded model.pte does not match the Hub SHA-256', {}),
                ('CAS Client Error: HTTP status client error (403 Forbidden)', {}),
                ('error sending request for url (https://huggingface.co/fixture)', {}),
                (XET_SEND_ERROR, {'HF_HUB_DISABLE_XET': '0'}),
                ('CAS Client Error: error decoding response body', {'HF_HUB_DISABLE_XET': '0'})]:
            with self.subTest(error=error):
                self.pull_errors.write_text(json.dumps({'xet': error}))
                self.pull_log.write_text('')
                output = self.play('settings', 'models', success=False, environment=environment)
                self.assertEqual(len(self.pull_log.read_text().splitlines()), 1)
                self.assertIn(error, output)
                self.assertNotIn('RESTART MUSE', output)
                self.assertFalse(self.selection.exists())

    def test_http_fallback_failure_stops_before_restart(self):
        self.pull_errors.write_text(json.dumps({
            'xet': 'CAS Client Error: Format error: error decoding response body',
            'http': 'HTTP download failed',
        }))
        result = self.play('settings', 'models', success=False)
        self.assertIn('HTTP download failed', result)
        self.assertEqual(len(self.pull_log.read_text().splitlines()), 2)
        self.assertNotIn('RESTART MUSE', result)
        self.assertFalse(self.selection.exists())

    def test_staging_stream_preserves_links_without_credentials_or_selection(self):
        # Simulate the two endpoints and exercise the actual tar stream.
        self.binary.write_text("""#!/bin/sh
set -eu
test "$*" = 'pull glimmer_1_5 --variant cuda-int4-text-vision'
repo="$HF_HUB_CACHE/models--meta-models--Muse-Glimmer-1.5-30B-ExecuTorch"
data="$XDG_DATA_HOME/muse-inference"
mkdir -p "$repo/blobs" "$repo/snapshots/rev/cuda-int4-text-vision" "$repo/refs" "$data/verified-exports"
echo rev > "$repo/refs/main"
echo model > "$repo/blobs/data"
ln -s ../../../blobs/data "$repo/snapshots/rev/cuda-int4-text-vision/model.pte"
touch "$data/verified-exports/receipt.json" "$repo/blobs/partial.incomplete" "$HF_HOME/token" "$data/default-model"
""")
        ssh = self.binary.parent / 'ssh'
        ssh.write_text("""#!/bin/sh
set -eu
test "$1 $2 $3" = '-T -- root@fixture'
test "$4" = 'sudo -n -u muse-inference tar --no-overwrite-dir -C /var/lib/muse-inference -xf -'
tar --no-overwrite-dir -C "$CT" -xf -
""")
        ssh.chmod(0o755)
        ct = self.root / 'ct'
        ct.mkdir()
        script = ROOT / 'examples/muse-inference/stage-glimmer-vision.sh'
        subprocess.run(['bash', str(script), 'root@fixture'], check=True, timeout=10,
                       env=dict(os.environ, HOME=str(self.home), CT=str(ct),
                                PATH=str(ssh.parent) + os.pathsep + os.environ['PATH']))
        model, = ct.rglob('model.pte')
        self.assertTrue(model.is_symlink())
        self.assertEqual(model.read_text(), 'model\n')
        self.assertEqual({f.name for f in ct.rglob('*') if f.is_file()},
                         {'main', 'model.pte', 'data', 'receipt.json'})

    def test_local_export_needs_cuda_data_and_uses_glimmer_1_0_profile(self):
        model = self.root / 'text "local".pte'
        model.write_bytes(b'fixture')
        options = dict(model='glimmer_1_0', local_model=str(model), dflash=False,
                       helion_kernels=False, prefix_cache_entries=0, systemd_log_to_files=True)
        self.assertIn('aoti_cuda_blob.ptd', self.play('settings', 'models', success=False, **options))
        (self.root / 'aoti_cuda_blob.ptd').write_bytes(b'fixture')
        self.play('settings', 'models', 'service', **options)
        config = tomllib.loads((self.config / 'muse.toml').read_text())
        self.assertEqual(config['model'], str(model))
        self.assertEqual(config['model_id'], 'muse-glimmer-30B')
        self.assertEqual(config['tokenizer'], 'tokenizers/glimmer_1_0')
        self.assertEqual(config['backends']['cuda'], {'dflash': False, 'helion_kernels': False})
        self.assertEqual(config['prefix_cache_entries'], 0)
        self.assertIn('StandardOutput=append:', self.unit.read_text())
        self.assertFalse(self.selection.exists())

    def test_local_vision_needs_real_companions_and_never_pulls(self):
        model = self.root / 'model.pte'
        model.write_bytes(b'fixture')
        (self.root / 'aoti_cuda_blob.ptd').write_bytes(b'fixture')
        pos = self.root / 'pos_embed.bin'
        for value, message in [(None, 'Missing local'), (b'', 'Empty local'),
                               (b'version https://git-lfs.github.com/spec/v1\n', 'Git LFS pointer')]:
            if value is not None:
                pos.write_bytes(value)
            output = self.play('settings', 'models', local_model=str(model), local_vision=True, success=False)
            self.assertIn(message, output)
            self.assertIn('pos_embed.bin', output)
        self.assertFalse(self.pull_log.exists())

    def test_mirror_check_only_needs_a_directory_url(self):
        inventory = self.root / 'inventory'
        inventory.mkdir()
        (inventory / 'hosts').write_text(
            '[ct_targets]\nct-test ansible_connection=local ansible_become=false '
            f'ansible_python_interpreter={sys.executable}\n')
        paths = []

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                paths.append(self.path)
                super().do_GET()

        directory = 'private-mirror/glimmer/cuda-int4-text-vision'
        (self.root / directory).mkdir(parents=True)
        names = ('model.pte', 'aoti_cuda_blob.ptd', 'pos_embed.bin')
        for name in names:
            (self.root / directory / name).write_bytes(b'weights')
        handler = functools.partial(Handler, directory=str(self.root))
        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}/{directory}/'
                for url in ['', 'file:///private-mirror', base]:
                    with self.subTest(url=url):
                        result = subprocess.run(
                            ['ansible-playbook', '-i', str(inventory), str(ROOT / 'examples/muse-inference/check-mirror.yml'),
                             '--limit', 'ct-test'] + (['-e', 'muse_mirror_url=' + url] if url else []),
                            capture_output=True, text=True, timeout=30,
                            env=dict(os.environ, ANSIBLE_HOME=str(self.root / 'ansible'),
                                     ANSIBLE_COLLECTIONS_PATH=str(self.root / 'collections'), ANSIBLE_NOCOLOR='1',
                                     no_proxy='127.0.0.1'))
                        output = result.stdout + result.stderr
                        self.assertNotIn('private-mirror', output)
                        if url == base:
                            self.assertEqual(result.returncode, 0, output)
                            self.assertEqual(output.count('GET HTTP 200 (7 bytes)'), 3)
                            self.assertIn('changed=0', output)
                        else:
                            self.assertEqual(result.returncode, 2, output)
                            self.assertIn('Set muse_mirror_url', output)
                            self.assertFalse(paths)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(paths, [f'/{directory}/{name}' for name in names])

    def test_mirror_check_reports_get_errors_despite_successful_head(self):
        examples = ROOT / 'examples/muse-inference'
        inventory = self.root / 'inventory.ini'
        inventory.write_text('[ct_targets]\nlocalhost ansible_connection=local\n')
        files = ('model.pte', 'aoti_cuda_blob.ptd', 'pos_embed.bin')
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_HEAD(self):
                self.send_response(200)
                self.end_headers()

            def do_GET(self):
                requests.append((self.path, self.headers.get('User-Agent')))
                if self.path.endswith('aoti_cuda_blob.ptd'):
                    self.send_error(403, 'private-server-message')
                    return
                self.send_response(200)
                html = self.path.endswith('pos_embed.bin')
                self.send_header('Content-Type', 'text/html' if html else 'application/octet-stream')
                self.send_header('Content-Length', '15' if html else '12000000000')
                self.end_headers()
                # The probe should close the connection without waiting for the body.
                self.connection.settimeout(5)
                self.connection.recv(1)

        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                for name in files:
                    conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
                    conn.request('HEAD', '/private-path/' + name)
                    with conn.getresponse() as response:
                        self.assertEqual(response.status, 200)
                    conn.close()
                values = dict(ansible_become=False, ansible_python_interpreter=sys.executable,
                              muse_mirror_url=f'http://127.0.0.1:{server.server_port}/private-path/',
                              muse_mirror_revision='fixture', muse_mirror_dir=str(self.root / 'export'),
                              muse_mirror_sha256={name: 'a' * 64 for name in files},
                              ct_model_artifacts_timeout=2, ct_model_artifacts_use_proxy=False)
                result = subprocess.run(
                    ['ansible-playbook', '-i', str(inventory), str(examples / 'check-mirror.yml'),
                     '-e', '@' + str(examples / 'glimmer-vision-mirror.yml'), '-e', json.dumps(values)],
                    capture_output=True, text=True, timeout=30,
                    env=dict(os.environ, ANSIBLE_HOME=str(self.root / 'ansible'),
                             ANSIBLE_COLLECTIONS_PATH=str(self.root / 'collections'), ANSIBLE_NOCOLOR='1',
                             http_proxy='http://127.0.0.1:1', no_proxy=''))
            finally:
                server.shutdown()
                thread.join()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 2, output)
        self.assertIn('Using the configured deployment artifact list', output)
        self.assertEqual(requests, [('/private-path/' + name, 'ansible-httpget') for name in files], output)
        self.assertIn('model.pte GET HTTP 200', output)
        self.assertIn('12000000000 bytes', output)
        self.assertIn('aoti_cuda_blob.ptd GET HTTP 403', output)
        self.assertIn('pos_embed.bin GET HTTP 200 HTML', output)
        self.assertNotIn('private-path', output)
        self.assertNotIn('private-server-message', output)
        self.assertFalse((self.root / 'export').exists())

    def test_vision_mirror_example_uses_git_pins_and_skips_the_hub(self):
        examples = ROOT / 'examples/muse-inference'
        verify = runpy.run_path(str(examples / 'verify-glimmer-vision.py'))['verify']
        checkout = self.root / 'clone'
        web = checkout / 'cuda-int4-text-vision'
        web.mkdir(parents=True)
        files = {name: b'fixture ' + name.encode() for name in ('model.pte', 'aoti_cuda_blob.ptd', 'pos_embed.bin')}
        for name, data in files.items():
            (web / name).write_text('version https://git-lfs.github.com/spec/v1\n'
                                    f'oid sha256:{hashlib.sha256(data).hexdigest()}\nsize {len(data)}\n')
        for args in [['init', '-q'], ['add', '.'], ['-c', 'user.name=Fixture', '-c', 'user.email=test@example.org',
                                                    'commit', '-qm', 'fixture']]:
            subprocess.run(['git', *args], cwd=checkout, check=True, env=dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null'))
        with self.assertRaisesRegex(SystemExit, 'git lfs pull'):
            verify(checkout)
        for name, data in files.items():
            (web / name).write_bytes(data)
        pins = verify(checkout)
        (web / 'model.pte').write_bytes(b'x' * len(files['model.pte']))
        with self.assertRaisesRegex(SystemExit, 'SHA-256'):
            verify(checkout)
        (web / 'model.pte').write_bytes(files['model.pte'])
        requests = []

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                requests.append(self.path)
                super().do_GET()

        target = self.root / 'export'
        user = pwd.getpwuid(os.getuid()) if os.getuid() else pwd.getpwnam('nobody')
        mirror_vars = yaml.safe_load((examples / 'glimmer-vision-mirror.yml').read_text())
        self.assertNotIn('muse_mirror_url', mirror_vars)
        self.values.update(mirror_vars)
        self.values.update(pins, muse_mirror_dir=str(target), ct_runtime_muse_inference_user=user.pw_name,
                           ct_runtime_muse_inference_resolver_options='single-request-reopen',
                           ct_runtime_muse_inference_group=grp.getgrgid(user.pw_gid).gr_name)
        handler = functools.partial(Handler, directory=str(web))
        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
            self.values['muse_mirror_url'] = f'http://127.0.0.1:{server.server_port}'
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                self.assertIn('changed=0', self.play('main', check=True))
                self.assertFalse(requests)
                parts = ('settings', 'models', 'service')
                first = self.play(*parts)
                self.assertEqual(first.count('RESTART MUSE'), 1)
                self.assertIn('changed=0', self.play(*parts))
                self.assertEqual(sorted(requests), sorted('/' + name for name in files))
                config = tomllib.loads((self.config / 'muse.toml').read_text())
                self.assertEqual(config['model'], str(target / 'model.pte'))
                self.assertTrue(config['backends']['cuda']['dflash'])
                self.assertEqual(config['backends']['cuda']['dflash_n_draft'], 15)
                (target / 'model.pte').write_bytes(b'previous')
                (web / 'model.pte').write_bytes(b'bad mirror')
                result = self.play(*parts, success=False)
                self.assertNotIn('RESTART MUSE', result)
                self.assertIn('model.pte (checksum verification failed)', result)
                self.assertNotIn(self.values['muse_mirror_url'], result)
                self.assertEqual((target / 'model.pte').read_bytes(), b'previous')
                self.assertFalse(self.pull_log.exists())
            finally:
                server.shutdown()
                thread.join()

    def prepare_pip_fixture(self):
        # Exercise the actual Ansible pip module without contacting a package index.
        tasks = yaml.safe_load((self.role / 'tasks/main.yml').read_text())
        deploy = next(task['block'] for task in tasks if 'block' in task)
        install = next(task for task in deploy if 'ansible.builtin.pip' in task)
        install['delay'] = 0
        (self.role / 'tasks/install_fixture.yml').write_text(yaml.safe_dump([install]))
        pip = self.venv / 'bin/pip'
        pip.write_text(f'#!{sys.executable}\n' + """
import json, os, sys
from pathlib import Path
root = Path(__file__).parent
with (root / 'calls').open('a') as log:
    print(json.dumps([sys.argv[1:], os.getenv('PIP_RESUME_RETRIES'),
                      os.getenv('RES_OPTIONS'), os.getenv('MUSE_FIXTURE')]), file=log)
errors = root / 'errors'
if errors.read_text():
    message, _, rest = errors.read_text().partition('\\n')
    errors.write_text(rest)
    sys.exit(message)
print('Successfully installed muse-inference-0.1.0rc7')
""")
        pip.chmod(0o755)
        return pip.parent / 'calls', pip.parent / 'errors'

    def test_pip_retries_interrupted_downloads_and_preserves_failures(self):
        calls, errors = self.prepare_pip_fixture()
        errors.write_text('error: incomplete-download')
        result = self.play('settings', 'install_fixture')
        self.assertEqual(result.count('RESTART MUSE'), 1, result)
        attempts = [json.loads(line) for line in calls.read_text().splitlines()]
        self.assertEqual(len(attempts), 2)
        for args, resume, _, _ in attempts:
            self.assertIn('--only-binary=muse-inference', args)
            self.assertNotIn('--no-index', args)
            self.assertIn('muse-inference==0.1.0rc7', args)
            self.assertEqual(args[args.index('--timeout') + 1], '120')
            self.assertEqual(args[args.index('--retries') + 1], '8')
            self.assertEqual(resume, '5')

        for message, count in [('No matching distribution found', 1), ('ReadTimeoutError', 2)]:
            with self.subTest(message=message):
                calls.write_text('')
                errors.write_text((message + '\n') * 2)
                result = self.play('settings', 'install_fixture', success=False,
                                   pip_timeout=60, pip_retries=0, pip_resume_retries=0)
                self.assertIn(message, result)
                self.assertNotIn('RESTART MUSE', result)
                self.assertEqual(len(calls.read_text().splitlines()), count)
                args, resume, _, _ = json.loads(calls.read_text().splitlines()[0])
                self.assertEqual(args[args.index('--timeout') + 1], '60')
                self.assertEqual(args[args.index('--retries') + 1], '0')
                self.assertEqual(resume, '0')

    def test_pip_dns_retry_only_inherits_requested_resolver_options(self):
        calls, errors = self.prepare_pip_fixture()
        errors.write_text('[Errno -3] Temporary failure in name resolution')
        self.play('settings', 'install_fixture',
                  environment={'RES_OPTIONS': 'single-request-reopen', 'MUSE_FIXTURE': 'runtime'})
        attempts = [json.loads(line) for line in calls.read_text().splitlines()]
        self.assertEqual(len(attempts), 2)
        for _, _, options, runtime in attempts:
            self.assertEqual(options, 'single-request-reopen')
            self.assertIsNone(runtime)

    def test_resolver_override_preserves_gpu_and_applies_to_pip_both_pulls_and_service(self):
        calls, errors = self.prepare_pip_fixture()
        errors.write_text('')
        self.pull_errors.write_text(json.dumps({'xet': XET_SEND_ERROR}))
        environment = {'CUDA_VISIBLE_DEVICES': '2', 'MUSE_FIXTURE': 'runtime', 'RES_OPTIONS': 'attempts:2'}
        options = dict(environment=environment, resolver_options=' single-request-reopen ')
        self.play('settings', 'install_fixture', 'models', 'service', **options)
        self.assertEqual(json.loads(calls.read_text())[2:], ['single-request-reopen', None])
        self.assertEqual([json.loads(line)[1:3] for line in self.pull_log.read_text().splitlines()],
                         [[None, 'single-request-reopen'], ['1', 'single-request-reopen']])
        env_file = self.config / 'muse.env'
        self.assertIn('CUDA_VISIBLE_DEVICES="2"', env_file.read_text())
        self.assertIn('RES_OPTIONS="single-request-reopen"', env_file.read_text())
        self.assertEqual(env_file.read_text().count('RES_OPTIONS='), 1)
        self.assertIn('changed=0', self.play('settings', 'models', 'service', **options))

        self.assertIn('RESTART MUSE', self.play('settings', 'service', environment=environment))
        self.assertIn('RES_OPTIONS="attempts:2"', env_file.read_text())
        del environment['RES_OPTIONS']
        self.assertIn('RESTART MUSE', self.play('settings', 'service', environment=environment))
        self.assertNotIn('RES_OPTIONS=', env_file.read_text())

    def test_local_wheelhouse_disables_index_and_requires_binary_dependencies(self):
        calls, errors = self.prepare_pip_fixture()
        errors.write_text('')
        wheels = self.root / 'wheels'
        wheels.mkdir()
        self.play('settings', 'install_fixture', pip_wheelhouse=str(wheels))
        args = json.loads(calls.read_text())[0]
        self.assertIn('--no-index', args)
        self.assertIn('--only-binary=:all:', args)
        self.assertEqual(args[args.index('--find-links') + 1], str(wheels))
        self.assertIn('muse-inference==0.1.0rc7', args)

    def test_minimal_ct_installs_sudo_before_service_user_tasks(self):
        # Root SSH can run administrative tasks without sudo, but become_user needs it.
        tasks = yaml.safe_load((self.role / 'tasks/main.yml').read_text())
        deploy = next(task['block'] for task in tasks if 'block' in task)
        probe = next(i for i, task in enumerate(deploy)
                     if task.get('ansible.builtin.import_tasks') == 'preflight.yml')
        self.assertTrue(deploy[probe]['become'])
        self.assertEqual(deploy[probe]['become_user'], '{{ ct_runtime_muse_inference_user }}')
        packages = [task['ansible.builtin.apt'] for task in deploy[:probe]
                    if 'ansible.builtin.apt' in task]
        self.assertTrue(any('sudo' in apt['name'] and apt['state'] == 'present' for apt in packages))

    def test_inventory_reports_command_failures_and_rejects_empty_success(self):
        tool = self.venv / 'bin/nvidia-smi'
        path = str(tool.parent) + os.pathsep + os.environ['PATH']
        with patch.dict(os.environ, PATH=path):
            tool.write_text('#!/bin/sh\necho "NVML fixture failure" >&2\nexit 1\n')
            tool.chmod(0o755)
            output = self.play('preflight', success=False)
            self.assertIn('NVML fixture failure', output)
            self.assertNotIn('failed_when_result', output)
            tool.write_text('#!/bin/sh\nexit 0\n')
            output = self.play('preflight', success=False)
            self.assertIn('nvidia-smi -L returned no GPUs', output)

    def test_driver_probe_rejects_old_drivers_and_invisible_devices(self):
        probe = runpy.run_path(str(self.role / 'files/check_cuda.py'))['check_cuda']

        class Driver:
            def cuInit(self, flags):
                return 0

            def cuDriverGetVersion(self, ptr):
                ctypes.cast(ptr, ctypes.POINTER(ctypes.c_int))[0] = self.version
                return 0

            def cuDeviceGet(self, ptr, index):
                return 100

        driver = Driver()
        driver.version = 12080
        with self.assertRaisesRegex(SystemExit, 'CUDA 13.2'):
            probe(driver)
        driver.version = 13020
        with self.assertRaisesRegex(SystemExit, 'cuDeviceGet failed'):
            probe(driver)

    def test_cuda_compatibility_stops_pull(self):
        # Substitute the device probe, leaving the actual command and SM checks intact.
        (self.role / 'files/check_cuda.py').write_text("print(86)")
        result = self.play('settings', 'preflight', 'models', require_nvidia_smi=False,
                           variant='cuda-nvfp4-text', success=False)
        self.assertIn('Found SM86', result)
        self.assertFalse(self.selection.exists())

    def test_health_and_served_id_must_both_match(self):
        responses = {'/health': {'status': 'unavailable'},
                     '/v1/models': {'data': [{'id': 'other'}]}}

        posts = []
        errors = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                posts.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                if errors:
                    status, code = errors.pop(0)
                    self.send_response(status)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Retry-After', '1')
                    self.end_headers()
                    self.wfile.write(json.dumps({'error': {'code': code}}).encode())
                    return
                self.do_GET()

            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(responses[self.path]).encode())

            def log_message(self, *args):
                pass

        with http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                options = dict(port=server.server_port, bind_host='0.0.0.0')
                self.assertIn('unavailable', self.play('readiness', success=False, **options))
                responses['/health']['status'] = 'ok'
                self.assertIn('other', self.play('readiness', success=False, **options))
                responses['/v1/models']['data'][0]['id'] = 'glimmer_1_5'
                self.play('readiness', **options)
                self.assertEqual(posts, [])
                chat = '/v1/chat/completions'
                responses[chat] = {'choices': []}
                self.play('readiness', success=False, check_inference=True, **options)
                responses[chat] = {'choices': [{'message': {'content': 'hello'}}]}
                self.play('readiness', check_inference=True, **options)
                self.assertEqual(posts[-1][0], chat)
                self.assertEqual(posts[-1][1]['model'], 'glimmer_1_5')
                self.assertNotIn('session_id', posts[-1][1])
                busy = (429, 'capacity_exhausted')
                options.update(check_inference=True, inference_capacity_retries=1)
                errors.append(busy)
                posts.clear()
                self.play('readiness', **options)
                self.assertEqual(len(posts), 2)
                errors.extend([busy, busy])
                posts.clear()
                failure = self.play('readiness', success=False, **options)
                self.assertIn('HTTP 429 capacity_exhausted', failure)
                self.assertIn('ct_runtime_muse_inference_evict_idle_sessions', failure)
                self.assertEqual(len(posts), 2)
                for status, code in [(429, 'rate_limit'), (500, 'capacity_exhausted'), busy]:
                    if (status, code) == busy:
                        options['inference_capacity_retries'] = 0
                    errors.append((status, code))
                    posts.clear()
                    self.play('readiness', success=False, **options)
                    self.assertEqual(len(posts), 1)
            finally:
                server.shutdown()
                thread.join()


if __name__ == '__main__':
    unittest.main()
