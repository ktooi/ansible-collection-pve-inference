"""Exercise common CT setup with isolated accounts, virtualenvs and PAM files."""

import grp
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / 'roles' / 'ct_runtime_common'


class RuntimeCommonTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='runtime-common-')
        self.root = Path(self.temporary.name)
        collection = self.root / 'collections/ansible_collections/ktooi/pve_inference'
        fixture = collection / 'roles/ct_runtime_common'
        fixture.parent.mkdir(parents=True)
        shutil.copytree(ROLE, fixture)

        # Exercise real stat, replace and backup operations on a private PAM file.
        self.pam = self.root / 'common-session'
        pam_vars = fixture / 'vars/main.yml'
        variables = yaml.safe_load(pam_vars.read_text())
        paths = variables['ct_runtime_common_pam_session_files']
        self.assertEqual(paths, dict.fromkeys(['Debian', 'Ubuntu'], '/etc/pam.d/common-session'))
        variables['ct_runtime_common_pam_session_files'] = dict.fromkeys(paths, str(self.pam))
        pam_vars.write_text(yaml.safe_dump(variables))

        # Keep the real role's conditions, imports, variables and file operations.
        # Only package and account mutations are stubbed on the development host.
        tasks = yaml.safe_load((fixture / 'tasks/main.yml').read_text())

        def stub_mutations(entries):
            for task in entries:
                for key in ('block', 'rescue', 'always'):
                    if key in task:
                        stub_mutations(task[key])
                for module in ('apt', 'package', 'user', 'group'):
                    action = 'ansible.builtin.' + module
                    if action in task:
                        task.pop(action)
                        task['ansible.builtin.debug'] = {'msg': 'STUB_' + module.upper()}

        stub_mutations(tasks)
        (fixture / 'tasks/main.yml').write_text(yaml.safe_dump(tasks, sort_keys=False))
        self.log = self.root / 'venv-calls.jsonl'
        fakebin = self.root / 'fakebin'
        fakebin.mkdir()
        python = fakebin / 'python3'
        python.write_text(
            f'#!{os.sys.executable}\n'
            'import json, pathlib, sys\n'
            f'with pathlib.Path({str(self.log)!r}).open("a") as log:\n'
            '    log.write(json.dumps(sys.argv[1:]) + "\\n")\n'
            'assert sys.argv[1:3] == ["-m", "venv"]\n'
            'assert len(sys.argv) == 4\n'
            'destination = pathlib.Path(sys.argv[3]) / "bin"\n'
            'destination.mkdir(parents=True)\n'
            '(destination / "activate").write_text("fixture activation\\n")\n')
        python.chmod(0o755)
        self.venv = self.root / 'runtime with spaces' / 'venv'
        self.runtime_dir = self.root / 'runtime-data'
        self.env = dict(
            os.environ, ANSIBLE_NOCOLOR='1',
            ANSIBLE_COLLECTIONS_PATH=str(self.root / 'collections'),
            ANSIBLE_HOME=str(self.root / 'ansible-home'),
            ANSIBLE_LOCAL_TEMP=str(self.root / 'tmp'),
            PATH=str(fakebin) + os.pathsep + os.environ.get('PATH', ''))

    def tearDown(self):
        self.temporary.cleanup()

    def run_role(self, **overrides):
        executable = shutil.which('ansible-playbook')
        self.assertIsNotNone(executable, 'Activate the ansible-core development venv')
        values = {
            'ansible_python_interpreter': os.sys.executable,
            'ansible_facts': {'distribution': 'Ubuntu', 'distribution_major_version': '24',
                              'os_family': 'Debian'},
            'ct_runtime_common_user': pwd.getpwuid(os.getuid()).pw_name,
            'ct_runtime_common_group': grp.getgrgid(os.getgid()).gr_name,
            'ct_runtime_common_home': str(self.root / 'service-home'),
            'ct_runtime_common_venv': str(self.venv),
            'ct_runtime_common_directories': [str(self.runtime_dir)],
        }
        values.update(overrides)
        playbook = self.root / 'test.yml'
        playbook.write_text(yaml.safe_dump([{
            'hosts': 'localhost', 'gather_facts': False, 'vars': values,
            'roles': ['ktooi.pve_inference.ct_runtime_common'],
        }], sort_keys=False))
        result = subprocess.run(
            [executable, '-i', 'localhost,', '-c', 'local', str(playbook)],
            capture_output=True, text=True, timeout=60, env=self.env)
        return result.returncode, result.stdout + result.stderr

    def test_existing_default_creates_venv_and_second_run_is_idempotent(self):
        self.pam.write_text('session optional pam_systemd.so\n')
        status, output = self.run_role()
        self.assertEqual(status, 0, output)
        self.assertTrue((self.venv / 'bin/activate').is_file())
        self.assertEqual(json.loads(self.log.read_text()), ['-m', 'venv', str(self.venv)])
        status, output = self.run_role()
        self.assertEqual(status, 0, output)
        self.assertIn('changed=0', output)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)
        self.assertEqual(self.pam.read_text(), 'session optional pam_systemd.so\n')
        self.assertFalse(list(self.root.glob('common-session.*~')))

    def test_pam_toggle_preserves_unmanaged_lines_and_backs_up_each_change(self):
        marker = '# ktooi.pve_inference disabled pam_systemd: '
        untouched = (
            '# session optional pam_systemd.so\n'
            '  #session optional pam_systemd.so debug\n'
            'auth optional pam_systemd.so\n'
            'session required pam_unix.so # pam_systemd.so\n'
            'session optional pam_exec.so pam_systemd.so\n'
            'session optional pam_systemd.so.other\n'
            'session optional pam_systemd_home.so\n'
            'session optional\npam_systemd.so\n'
        )
        rules = [
            'session\toptional\tpam_systemd.so \n',
            '  session optional /usr/lib/security/pam_systemd.so class=user # keep\n',
            '-session [success=ok default=ignore] pam_systemd.so',
        ]
        original = untouched + ''.join(rules)
        disabled = untouched + ''.join(marker + rule for rule in rules)
        self.pam.write_text(original)
        self.pam.chmod(0o640)
        for disable, expected, backups in [(True, disabled, [original]), (False, original, [original, disabled])]:
            for repeat in (False, True):
                status, output = self.run_role(ct_runtime_common_disable_pam_systemd=disable)
                self.assertEqual(status, 0, output)
                if repeat:
                    self.assertIn('changed=0', output)
                self.assertEqual(self.pam.read_text(), expected)
                self.assertEqual(self.pam.stat().st_mode & 0o777, 0o640)
                self.assertCountEqual([p.read_text() for p in self.root.glob('common-session.*~')], backups)

    def test_standalone_pam_playbook_uses_group_vars_and_supports_check_mode(self):
        playbook = self.root / 'ct_pam_systemd.yml'
        shutil.copyfile(ROOT / 'playbooks/ct_pam_systemd.yml', playbook)
        inventory = self.root / 'inventory'
        (inventory / 'group_vars').mkdir(parents=True)
        (inventory / 'hosts').write_text(
            '[ct_targets]\nlocalhost ansible_connection=local ansible_become=false\n')
        (inventory / 'group_vars/ct_targets.yml').write_text('ct_runtime_common_disable_pam_systemd: true\n')
        overrides = {'ansible_python_interpreter': os.sys.executable, 'ansible_facts': {'distribution': 'Debian'}}
        line = 'session optional pam_systemd.so\n'
        self.pam.write_text(line)
        for check in (True, False):
            result = subprocess.run(
                ['ansible-playbook', '-i', str(inventory), str(playbook), '-e', json.dumps(overrides),
                 '--diff', *(['--check'] if check else [])],
                capture_output=True, text=True, timeout=60, env=self.env)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            self.assertIn('changed=1', output)
            self.assertIn('+# ktooi.pve_inference disabled pam_systemd: ' + line, output)
            self.assertNotIn('STUB_APT', output)
            self.assertFalse(self.log.exists())
            self.assertEqual(self.pam.read_text() == line, check)
            self.assertEqual(bool(list(self.root.glob('common-session.*~'))), not check)

    def test_pam_skips_missing_files_symlinks_and_other_distributions(self):
        settings = {'ct_runtime_common_disable_pam_systemd': True}
        status, output = self.run_role(**settings)
        self.assertEqual(status, 0, output)
        self.assertFalse(self.pam.exists())
        target = self.root / 'other-session'
        line = 'session optional pam_systemd.so\n'
        target.write_text(line)
        self.pam.symlink_to(target)
        status, output = self.run_role(**settings)
        self.assertEqual(status, 0, output)
        self.assertTrue(self.pam.is_symlink())
        self.assertEqual(target.read_text(), line)
        self.pam.unlink()
        self.pam.write_text(line)
        facts = {'distribution': 'Rocky', 'distribution_major_version': '9', 'os_family': 'RedHat'}
        status, output = self.run_role(ansible_facts=facts, **settings)
        self.assertEqual(status, 0, output)
        self.assertIn('changed=0', output)
        self.assertEqual(self.pam.read_text(), line)
        self.assertFalse(list(self.root.glob('common-session.*~')))

    def test_pam_rejects_a_string_boolean_before_any_change(self):
        line = 'session optional pam_systemd.so\n'
        self.pam.write_text(line)
        status, output = self.run_role(ct_runtime_common_disable_pam_systemd='false')
        self.assertNotEqual(status, 0, output)
        self.assertIn('ct_runtime_common_disable_pam_systemd must be a YAML boolean', output)
        self.assertEqual(self.pam.read_text(), line)
        self.assertNotIn('STUB_APT', output)

    def test_native_runtime_skips_venv_but_keeps_common_preparation(self):
        status, output = self.run_role(ct_runtime_common_create_venv=False)
        self.assertEqual(status, 0, output)
        self.assertFalse(self.log.exists())
        self.assertFalse(self.venv.exists())
        self.assertTrue(self.runtime_dir.is_dir())
        self.assertIn('STUB_USER', output)
        self.assertIn('STUB_GROUP', output)

    def test_string_boolean_is_rejected_before_mutations(self):
        status, output = self.run_role(ct_runtime_common_create_venv='false')
        self.assertNotEqual(status, 0, output)
        self.assertIn('must be a YAML boolean', output)
        self.assertFalse(self.log.exists())
        self.assertFalse(self.runtime_dir.exists())
        self.assertNotIn('STUB_USER', output)
        self.assertNotIn('STUB_APT', output)


if __name__ == '__main__':
    unittest.main()
