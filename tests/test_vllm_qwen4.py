"""Exercise the Qwen4 examples without fetching weights or requiring CUDA."""

import http.server
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import yaml


ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / 'roles/ct_runtime_vllm'
EXAMPLES = ROOT / 'examples/vllm'


class Qwen4Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='vllm-qwen4-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / 'bin').mkdir()
        self.settings = yaml.safe_load((ROLE / 'defaults/main.yml').read_text())
        self.settings.update(yaml.safe_load((EXAMPLES / 'qwen4-35b-a3b.yml').read_text()))
        self.settings.update(ansible_python_interpreter=sys.executable,
                             ct_runtime_common_venv=str(self.root),
                             ct_runtime_vllm_served_model_name_effective='{{ ct_runtime_vllm_served_model_name }}')

    def play(self, tasks, success=True, **overrides):
        play = self.root / 'test.yml'
        play.write_text(yaml.safe_dump([{
            'hosts': 'localhost', 'gather_facts': False,
            'vars': {**self.settings, **overrides},
            'tasks': tasks,
            'handlers': [{'name': 'Restart vllm', 'ansible.builtin.debug': {'msg': 'RESTART'}}],
        }]))
        result = subprocess.run(
            ['ansible-playbook', '-i', 'localhost,', '-c', 'local', str(play)],
            env=dict(os.environ, ANSIBLE_HOME=str(self.root / 'ansible'), ANSIBLE_NOCOLOR='1'),
            text=True, capture_output=True, timeout=60)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0 if success else 2, output)
        return output

    def test_nightly_pin_rejects_conflicts_before_installing(self):
        tasks = yaml.safe_load((ROLE / 'tasks/serving_settings.yml').read_text())
        for key, value in [('nightly_commit', '../nightly'), ('version', '0.35.0'),
                           ('backend', 'omni'), ('torch_package', 'torch==2.0'),
                           ('check_ready', 'false'), ('readiness_retries', 0)]:
            with self.subTest(key=key):
                self.play(tasks, success=False, **{'ct_runtime_vllm_' + key: value})

    def test_nightly_resolves_one_exact_version_and_restarts_only_on_change(self):
        jobs = yaml.safe_load((ROLE / 'tasks/nightly.yml').read_text())
        upstream = jobs[0]['ansible.builtin.uri']['url']
        self.assertIn('/{{ ct_runtime_vllm_nightly_commit }}/cu132/vllm/metadata.json', upstream)
        jobs[0] = {'ansible.builtin.set_fact': {
            'ct_runtime_vllm_nightly_manifest': {'content': '{{ manifest | to_json }}'}}}
        jobs = [task for task in jobs if 'ansible.builtin.pip' not in task]
        binary = self.root / 'bin/uv'
        binary.write_text(f'#!{sys.executable}\n' + """
import sys, json
from pathlib import Path
log = Path(sys.argv[0]).with_name('args')
print('Checked 1 package in 1ms' if log.exists() else 'Installed 1 package in 1ms', file=sys.stderr)
log.write_text(json.dumps(sys.argv[1:]))
""")
        binary.chmod(0o755)
        version = '0.1.dev53+gd38ccb1d6'
        wheels = [{'filename': f'vllm-{version}-cp38-abi3-manylinux_2_28_{arch}.whl'}
                  for arch in ['x86_64', 'aarch64']]
        self.play(jobs, manifest=[], success=False)
        self.play(jobs, manifest=wheels + [{'filename': 'vllm-0.35.0-py3-none-any.whl'}], success=False)
        self.assertFalse(binary.with_name('args').exists())
        self.assertIn('RESTART', self.play(jobs, manifest=wheels))
        args = json.loads(binary.with_name('args').read_text())
        self.assertIn('vllm==' + version, args)
        self.assertIn('--torch-backend=cu132', args)
        self.assertIn('https://wheels.vllm.ai/' + self.settings['ct_runtime_vllm_nightly_commit'] + '/cu132', args)
        self.assertIn('changed=0', self.play(jobs, manifest=wheels))

    def test_examples_reach_vllm_serve_as_distinct_arguments(self):
        executable = self.root / 'bin/vllm'
        executable.write_text(f'#!{sys.executable}\nimport sys, json\nprint(json.dumps(sys.argv[1:]))\n')
        executable.chmod(0o755)
        tasks = yaml.safe_load((ROLE / 'tasks/serving_settings.yml').read_text())
        for name in ['env', 'service']:
            tasks.append({'ansible.builtin.template': {
                'src': str(ROLE / f'templates/vllm.{name}.j2'), 'dest': str(self.root / name)}})
        for suffix, tp, indexer in [('', '4', 'bf16'), ('-FP8', '1', 'fp8')]:
            values = yaml.safe_load((EXAMPLES / f'qwen4-35b-a3b{suffix.lower()}.yml').read_text())
            values['ct_runtime_common_venv'] = str(self.root)
            self.play(tasks, **values)
            env = dict(line.split('=', 1) for line in (self.root / 'env').read_text().splitlines() if '=' in line)
            self.assertEqual(env['VLLM_ENGINE_READY_TIMEOUT_S'], '3600')
            unit = (self.root / 'service').read_text()
            cmd = next(line.split('=', 1)[1] for line in unit.splitlines() if line.startswith('ExecStart='))
            args = json.loads(subprocess.check_output(shlex.split(cmd), env=env, text=True, timeout=10))
            self.assertEqual(args[:2], ['serve', 'Qwen/Qwen4-35B-A3B' + suffix])
            for key, value in [('--host', '127.0.0.1'), ('--port', '8200'), ('--tensor-parallel-size', tp),
                               ('--attention-config.indexer_kv_dtype', indexer), ('--served-model-name', 'qwen4'),
                               ('--tool-call-parser', 'qwen4'), ('--reasoning-parser', 'qwen4')]:
                self.assertEqual(args[args.index(key) + 1], value, args)
            self.assertIn('--enable-auto-tool-choice', args)
            self.assertIn('--enable-prefix-caching', args)
            self.assertEqual('--language-model-only' in args, tp == '4')

    def test_preflight_checks_model_parsers_and_parallelism(self):
        script = str(ROLE / 'files/check_qwen4.py')
        registry, reasoning, tools, torch = Mock(), Mock(), Mock(), Mock()
        modules = {'vllm.model_executor.models.registry': registry, 'vllm.reasoning': reasoning,
                   'vllm.tool_parsers': tools, 'torch': torch}
        with patch.dict(sys.modules, modules), patch.object(sys, 'argv', [script, '4', '1']):
            registry.ModelRegistry.get_supported_archs.return_value = {'Qwen4ExpForConditionalGeneration'}
            with self.assertRaisesRegex(SystemExit, 'Qwen4Moe'):
                runpy.run_path(script)
            registry.ModelRegistry.get_supported_archs.return_value = {'Qwen4MoeForConditionalGeneration'}
            reasoning.ReasoningParserManager.list_registered.return_value = ['qwen4']
            tools.ToolParserManager.list_registered.return_value = ['qwen3_coder']
            with self.assertRaisesRegex(SystemExit, 'parser'):
                runpy.run_path(script)
            tools.ToolParserManager.list_registered.return_value = ['qwen4']
            torch.cuda.device_count.return_value = 2
            with self.assertRaisesRegex(SystemExit, 'requires 4 GPUs'):
                runpy.run_path(script)
            torch.cuda.device_count.return_value = 4
            runpy.run_path(script)

    def test_readiness_requires_health_and_the_correct_served_id(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.paths.append(self.path)
                self.send_response(503 if len(self.server.paths) == 1 else 200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"data":[{"id":"qwen4"}]}' if self.path == '/v1/models' else b'{}')

            def log_message(self, *args):
                pass

        tasks = yaml.safe_load((ROLE / 'tasks/readiness.yml').read_text())
        with http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
            server.paths = []
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                self.settings.update(ct_runtime_vllm_port=server.server_port, ct_runtime_vllm_bind_host='0.0.0.0',
                                     ct_runtime_vllm_readiness_retries=1, ct_runtime_vllm_readiness_delay=0)
                self.play(tasks)
                self.assertEqual(server.paths, ['/health', '/health', '/v1/models'])
                self.play(tasks, success=False, ct_runtime_vllm_pass_served_model_name=False)
            finally:
                server.shutdown()
                thread.join()
