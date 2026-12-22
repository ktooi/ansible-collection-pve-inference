"""Exercise the Qwen4 examples without fetching weights or requiring CUDA."""

import errno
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
NVIDIA = EXAMPLES / 'overrides/nvidia-nvfp4-512k.yml'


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

    def play(self, tasks, success=True, extra_vars_file=None, **overrides):
        play = self.root / 'test.yml'
        play.write_text(yaml.safe_dump([{
            'hosts': 'localhost', 'gather_facts': False,
            'vars': {**self.settings, **overrides},
            'tasks': tasks,
            'handlers': [{'name': 'Restart vllm', 'ansible.builtin.debug': {'msg': 'RESTART'}}],
        }]))
        command = ['ansible-playbook', '-i', 'localhost,', '-c', 'local', str(play)]
        if extra_vars_file:
            command.extend(['-e', '@' + str(extra_vars_file)])
        result = subprocess.run(
            command,
            env=dict(os.environ, ANSIBLE_HOME=str(self.root / 'ansible'), ANSIBLE_NOCOLOR='1'),
            text=True, capture_output=True, timeout=60)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0 if success else 2, output)
        return output

    def test_nightly_pin_rejects_conflicts_before_installing(self):
        tasks = yaml.safe_load((ROLE / 'tasks/serving_settings.yml').read_text())
        for key, value in [('nightly_commit', '../nightly'), ('backend', 'omni'),
                           ('check_ready', 'false'), ('check_model_root', 'true'), ('check_model_len', 'true'),
                           ('readiness_retries', 0),
                           ('qwen4_headroom_mib', -1), ('qwen4_headroom_mib', True)]:
            with self.subTest(key=key):
                self.play(tasks, success=False, **{'ct_runtime_vllm_' + key: value})
        self.play(tasks, success=False, ct_runtime_vllm_check_model_len=True, ct_runtime_vllm_max_model_len='auto')

    def test_nightly_profiles_clear_inherited_pins_and_report_explicit_conflicts(self):
        tasks = yaml.safe_load((ROLE / 'tasks/serving_settings.yml').read_text())
        pins = {'ct_runtime_vllm_version': '0.35.0', 'ct_runtime_vllm_torch_package': 'torch==2.0'}
        for profile in EXAMPLES.glob('qwen4-*.yml'):
            with self.subTest(profile=profile.name):
                self.play(tasks, extra_vars_file=profile, **pins)
        for overrides in [{key: value} for key, value in pins.items()] + [pins]:
            with self.subTest(keys=list(overrides)):
                output = self.play(tasks, success=False, **overrides)
                self.assertIn('Set ' + ' and '.join(overrides) + ' to', output)
                for value in overrides.values():
                    self.assertNotIn(value, output)
        self.play(tasks, ct_runtime_vllm_nightly_commit='', **pins)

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
        for suffix, model, tp, indexer, overlay in [
            ('', 'Qwen/Qwen4-35B-A3B', '4', 'bf16', None),
            ('-fp8', 'Qwen/Qwen4-35B-A3B-FP8', '1', 'fp8', None),
            ('-rtx3090-shared', 'RadixArk/Qwen4-35B-A3B-NVFP4', '4', 'bf16', None),
            ('-rtx3090-shared', '/srv/models/Qwen4-35B-A3B-NVFP4', '4', 'bf16', None),
            ('-rtx3090-shared', 'nvidia/Qwen4-35B-A3B-NVFP4', '4', 'bf16', NVIDIA),
            ('-rtx3090-shared', '/srv/models/nvidia/Qwen4-35B-A3B-NVFP4', '4', 'bf16', NVIDIA),
        ]:
            values = yaml.safe_load((EXAMPLES / f'qwen4-35b-a3b{suffix}.yml').read_text())
            if overlay:
                values.update(yaml.safe_load(overlay.read_text()))
                self.assertTrue(values['ct_runtime_vllm_check_model_root'])
            values['ct_runtime_common_venv'] = str(self.root)
            local = model.startswith('/')
            if local:
                values.update(ct_runtime_vllm_model=model, qwen4_tokenizer_dir='/srv/models/Qwen4-35B-A3B-processor')
            self.play(tasks, **values)
            env = dict(line.split('=', 1) for line in (self.root / 'env').read_text().splitlines() if '=' in line)
            self.assertEqual(env['VLLM_ENGINE_READY_TIMEOUT_S'], '3600')
            unit = (self.root / 'service').read_text()
            cmd = next(line.split('=', 1)[1] for line in unit.splitlines() if line.startswith('ExecStart='))
            args = json.loads(subprocess.check_output(shlex.split(cmd), env=env, text=True, timeout=10))
            self.assertEqual(args[:2], ['serve', model])
            for key, value in [('--host', '127.0.0.1'), ('--port', '8200'), ('--tensor-parallel-size', tp),
                               ('--attention-config.indexer_kv_dtype', indexer), ('--served-model-name', 'qwen4'),
                               ('--tool-call-parser', 'qwen4'), ('--reasoning-parser', 'qwen4')]:
                self.assertEqual(args[args.index(key) + 1], value, args)
            self.assertIn('--enable-auto-tool-choice', args)
            self.assertIn('--enable-prefix-caching', args)
            self.assertEqual('--language-model-only' in args, tp == '4')
            if suffix == '-rtx3090-shared':
                self.assertEqual(args[args.index('--tokenizer-mode') + 1], 'hf')
                self.assertEqual(args.count('--tokenizer'), 1)
                tokenizer = args[args.index('--tokenizer') + 1]
                if local:
                    self.assertEqual(tokenizer, values['qwen4_tokenizer_dir'])
                    self.assertNotIn('--tokenizer-revision', args)
                    self.assertNotIn('huggingface/Qwen4-35B-A3B-processor', args)
                else:
                    self.assertEqual(tokenizer, 'huggingface/Qwen4-35B-A3B-processor')
                    self.assertEqual(args[args.index('--tokenizer-revision') + 1],
                                     '97188f0b9395837c8d11643d09670291a9634dea')
                self.assertEqual(values['ct_runtime_vllm_qwen4_headroom_mib'], 1024)
                self.assertTrue(values['ct_runtime_vllm_check_ready'])
                self.assertTrue(values['ct_runtime_vllm_check_model_len'])
                if overlay and not local:
                    self.assertEqual(args[args.index('--revision') + 1], '00b1f612ea8c24739c2fc38d010d92ce54349e22')
                else:
                    self.assertNotIn('--revision', args)
                for key, value in [('--gpu-memory-utilization', '0.65' if overlay else '0.5'),
                                   ('--kv-cache-dtype', 'auto'), ('--max-model-len', '524288' if overlay else '262144'),
                                   ('--max-num-seqs', '1'),
                                   ('--max-num-batched-tokens', '2048'), ('--mamba-ssm-cache-dtype', 'bfloat16')]:
                    self.assertEqual(args[args.index(key) + 1], value, args)
                self.assertIn('--enable-chunked-prefill', args)
                self.assertIn('--enforce-eager', args)
                self.assertNotIn('--trust-remote-code', args)
                self.assertNotIn('--speculative_config', args)
            else:
                self.assertNotIn('--tokenizer', args)
                self.assertNotIn('--tokenizer-mode', args)

    def test_opencode_v1_targets_the_shared_profile(self):
        profile = yaml.safe_load((EXAMPLES / 'qwen4-35b-a3b-rtx3090-shared.yml').read_text())
        config = json.loads((EXAMPLES / 'opencode-v1.json').read_text())
        provider_id, model_id = config['model'].split('/')
        provider = config['provider'][provider_id]
        model = provider['models'][model_id]
        self.assertEqual(config['small_model'], config['model'])
        self.assertEqual(model_id, profile['ct_runtime_vllm_served_model_name'])
        self.assertEqual(provider['npm'], '@ai-sdk/openai-compatible')
        self.assertEqual(provider['options']['baseURL'], 'http://127.0.0.1:18200/v1')
        self.assertEqual(model['limit']['context'], profile['ct_runtime_vllm_max_model_len'])
        self.assertTrue(0 < model['limit']['output'] < model['limit']['context'])
        self.assertEqual(model['tool_call'], profile['ct_runtime_vllm_enable_auto_tool_choice'])
        self.assertEqual(model['modalities']['input'], ['text'])

    def test_opencode_sends_qwen4_effort_to_the_hf_template(self):
        config = json.loads((EXAMPLES / 'opencode-v1.json').read_text())
        model = config['provider']['vllm-qwen4']['models']['qwen4']
        self.assertEqual(set(model['variants']), {'off', 'low', 'high', 'xhigh'})
        for name, options in [('default', model['options']), *model['variants'].items()]:
            with self.subTest(variant=name):
                # vLLM gives a top-level effort precedence over template kwargs.
                self.assertNotIn('reasoningEffort', options)
                self.assertNotIn('reasoning_effort', options)
                expected = 'off' if name == 'default' else name
                self.assertEqual(options['chat_template_kwargs']['reasoning_effort'], expected)

    def test_preflight_checks_model_parsers_and_parallelism(self):
        script = str(ROLE / 'files/check_qwen4.py')
        registry, reasoning, tools, torch = Mock(), Mock(), Mock(), Mock()
        modules = {'vllm.model_executor.models.registry': registry, 'vllm.reasoning': reasoning,
                   'vllm.tool_parsers': tools, 'torch': torch}
        with patch.dict(sys.modules, modules), patch.object(sys, 'argv', [script, '4', '1', '0.5', '0']):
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
            nodes = [Path(f'/dev/nvidia{i}') for i in range(4)]
            with (patch.object(Path, 'glob', return_value=nodes[:2]) as devices,
                  patch.object(Path, 'is_char_device', return_value=True),
                  patch.object(os, 'open', return_value=123) as device_open,
                  patch.object(os, 'close') as device_close):
                with self.assertRaisesRegex(SystemExit, 'requires 4 GPUs') as error:
                    runpy.run_path(script)
                self.assertIn('TP=4, PP=1', str(error.exception))
                self.assertIn('nvidia0, nvidia1', str(error.exception))
                self.assertIn('ct_instance_nvidia_gpus', str(error.exception))
                devices.return_value = nodes
                with patch.dict(os.environ, CUDA_VISIBLE_DEVICES='0,1'), self.assertRaises(SystemExit) as error:
                    runpy.run_path(script)
                self.assertIn('CUDA_VISIBLE_DEVICES is set', str(error.exception))
                self.assertIn('Device open errors: none', str(error.exception))
                self.assertIn('cgroup', str(error.exception))
                self.assertNotIn('ct_instance_nvidia_gpus', str(error.exception))
                device_close.reset_mock()
                device_open.side_effect = [10, 11, PermissionError(errno.EPERM, 'blocked'),
                                           PermissionError(errno.EACCES, 'denied')]
                with self.assertRaisesRegex(SystemExit, 'nvidia2=EPERM, nvidia3=EACCES') as error:
                    runpy.run_path(script)
                self.assertIn('ct_instance_nvidia_gpus', str(error.exception))
                self.assertEqual([c.args[0] for c in device_close.call_args_list], [10, 11])
                device_open.reset_mock()
                torch.cuda.device_count.return_value = 4
                runpy.run_path(script)
                device_open.assert_not_called()
            torch.cuda.mem_get_info.assert_not_called()
            sys.argv[-1] = '1024'
            gib = 1024**3
            torch.cuda.mem_get_info.return_value = (13 * gib, 24 * gib)
            runpy.run_path(script)
            torch.cuda.mem_get_info.side_effect = [(free * gib, 24 * gib) for free in (16, 16, 12, 15)]
            with self.assertRaisesRegex(SystemExit, 'GPU 2: 12288 MiB free, 13312 MiB required'):
                runpy.run_path(script)

    def test_memory_check_only_applies_to_cold_starts(self):
        tasks = yaml.safe_load((ROLE / 'tasks/qwen4.yml').read_text())
        tasks[1]['ansible.builtin.command']['stdin'] = (
            f'import sys, json\nfrom pathlib import Path\nPath("{self.root}/argv").write_text(json.dumps(sys.argv))'
        )
        (self.root / 'bin/python').symlink_to(sys.executable)
        for rc, margin, expected in [(3, 1024, 1024), (4, 1024, 1024), (0, 1024, 0), (1, 0, 0)]:
            with self.subTest(rc=rc, margin=margin):
                tasks[0]['ansible.builtin.command']['argv'] = ['/bin/sh', '-c', f'exit {rc}']
                self.play(tasks, ct_runtime_vllm_qwen4_headroom_mib=margin, ct_runtime_vllm_gpu_memory_utilization=0.5)
                self.assertEqual(json.loads((self.root / 'argv').read_text()),
                                 ['-', '4', '1', '0.5', str(expected)])

    def test_readiness_checks_the_context_of_the_requested_model_only_when_enabled(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.paths.append(self.path)
                self.send_response(503 if len(self.server.paths) == 1 else 200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                body = {'data': self.server.models} if self.path == '/v1/models' else {}
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args):
                pass

        tasks = yaml.safe_load((ROLE / 'tasks/readiness.yml').read_text())
        with http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
            server.paths = []
            server.models = [{'id': 'other', 'max_model_len': 524288}, {'id': 'qwen4'}]
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                self.settings.update(ct_runtime_vllm_port=server.server_port, ct_runtime_vllm_bind_host='0.0.0.0',
                                     ct_runtime_vllm_readiness_retries=1, ct_runtime_vllm_readiness_delay=0)
                self.play(tasks)
                self.assertEqual(server.paths, ['/health', '/health', '/v1/models'])
                self.play(tasks, success=False, ct_runtime_vllm_pass_served_model_name=False)
                self.settings.update(ct_runtime_vllm_check_model_len=True, ct_runtime_vllm_max_model_len=262144)
                self.assertIn('max_model_len=missing', self.play(tasks, success=False))
                for length in [131072, 262144, 524288]:
                    with self.subTest(length=length):
                        server.models[1]['max_model_len'] = length
                        output = self.play(tasks, success=length >= 262144)
                        if length < 262144:
                            self.assertIn('Expected at least 262144 tokens', output)
                # The same public alias can survive a checkpoint swap.
                self.settings.update(yaml.safe_load(NVIDIA.read_text()))
                server.models[0]['root'] = self.settings['ct_runtime_vllm_model']
                self.assertIn('root=missing', self.play(tasks, success=False))
                server.models[1]['root'] = 'RadixArk/Qwen4-35B-A3B-NVFP4'
                self.assertIn('root=RadixArk/', self.play(tasks, success=False))
                server.models[1]['root'] = self.settings['ct_runtime_vllm_model']
                server.models[1]['max_model_len'] = 262144
                self.assertIn('Expected at least 524288 tokens', self.play(tasks, success=False))
                server.models[1]['max_model_len'] = 524288
                self.play(tasks)
            finally:
                server.shutdown()
                thread.join()
