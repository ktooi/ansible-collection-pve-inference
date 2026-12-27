"""Run the kernel preparation tasks against a private boot tree and fake package tools."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROLE = Path(__file__).resolve().parents[1] / 'roles/host_nvidia_gpu'
RUNNING = '6.8.1-9-pve'
LATEST = '6.8.1-10-pve'
FIXTURE_APT = """
from ansible.module_utils.basic import AnsibleModule
import os

module = AnsibleModule(argument_spec={
    'name': {'type': 'list'}, 'state': {'type': 'str'}, 'default_release': {'type': 'str'},
    'fail_on_autoremove': {'type': 'bool', 'required': True},
})
if not module.params['fail_on_autoremove'] or os.getenv('FAIL') == 'apt':
    module.fail_json(msg='Header installation failed')
with open(os.environ['ROOT'] + '/calls', 'a') as log:
    print('apt', *module.params['name'], file=log)
module.exit_json(changed=False)
"""
TOOL = r"""#!/bin/sh
set -eu
tool=${0##*/}
echo "$tool $*" >> "$ROOT/calls"
case "$tool $1" in
  "dpkg --audit") ;;
  "dpkg-query -W")
    if [ "$FAIL" = held ]; then echo "hold ok installed"; else echo "install ok installed"; fi ;;
  "dkms autoinstall") test "$FAIL" != build ;;
  "depmod -a") test "$FAIL" != index ;;
  "dkms status") cat "$ROOT/status" ;;
  "modinfo -k") echo "$ROOT/modules/$2/$4.ko" ;;
  "modinfo -F")
    case "$2" in
      vermagic) test "$FAIL" != magic || { echo "old-kernel SMP"; exit 0; }
                echo "$(basename "$(dirname "$3")") SMP" ;;
      version) cat "$3" ;;
    esac ;;
  *) exit 1 ;;
esac
"""


class KernelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        role = root / 'roles' / ROLE.name
        shutil.copytree(ROLE, role)
        (root / 'library').mkdir()
        (root / 'library/fixture_apt.py').write_text(FIXTURE_APT)
        for path in [role / 'tasks/kernel_plan.yml', role / 'tasks/kernel_headers.yml']:
            path.write_text(path.read_text().replace('/lib/modules', str(root / 'modules'))
                            .replace('/boot', str(root / 'boot'))
                            .replace('ansible.builtin.apt:', 'ansible.legacy.fixture_apt:'))
        (root / 'boot').mkdir()
        (root / 'boot/vmlinuz-9.0.1-1-generic').touch()
        for release, driver in [(RUNNING, 'nvidia'), (LATEST, 'nvidia-current')]:
            (root / 'boot' / ('vmlinuz-' + release)).touch()
            path = root / 'modules' / release
            (path / 'build').mkdir(parents=True)
            (path / 'build/Makefile').touch()
            for name in [driver, driver + '-uvm']:
                (path / (name + '.ko')).write_text('560.1')
        (root / 'status').write_text(f'nvidia/560.1, {RUNNING}, x86_64: installed\n'
                                     f'nvidia-current/560.1, {LATEST}, x86_64: installed\n')
        for name in ['dkms', 'modinfo', 'depmod', 'dpkg', 'dpkg-query']:
            tool = root / name
            tool.write_text(TOOL)
            tool.chmod(0o755)

    def play(self, check=False, fail='', expected=0, major='13', **settings):
        root = self.root
        playbook = root / 'play.yml'
        variables = {'ansible_facts': {'os_family': 'Debian', 'distribution_major_version': major,
                                       'kernel': RUNNING}}
        variables.update({'host_nvidia_gpu_' + k: v for k, v in settings.items()})
        playbook.write_text(yaml.safe_dump([{
            'hosts': 'localhost', 'gather_facts': False,
            'vars': variables,
            'environment': {'PATH': f"{root}:{os.environ['PATH']}", 'ROOT': str(root), 'FAIL': fail},
            'tasks': [{'ansible.builtin.import_role': {'name': ROLE.name, 'tasks_from': 'kernel_only'}}],
        }]))
        command = ['ansible-playbook', '-i', 'localhost,', '-c', 'local', str(playbook)]
        result = subprocess.run(command + (['--check'] if check else []),
                                env=dict(os.environ, ANSIBLE_HOME=str(root / 'ansible-home'),
                                         ANSIBLE_LOCAL_TEMP=str(root / 'tmp'), ANSIBLE_NOCOLOR='1'),
                                text=True, capture_output=True, timeout=60)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, output)
        return output

    def calls(self):
        path = self.root / 'calls'
        return path.read_text() if path.exists() else ''

    def test_verify_before_every_reboot_and_refresh_the_kernel_afterwards(self):
        tasks = yaml.safe_load((ROLE / 'tasks/main.yml').read_text())
        verify = next(i for i, task in enumerate(tasks)
                      if task.get('ansible.builtin.import_tasks') == 'kernel_modules.yml')
        reboots = [i for i, task in enumerate(tasks) if 'ansible.builtin.reboot' in task]
        self.assertTrue(reboots)
        for i in reboots:
            self.assertLess(verify, i)
            self.assertEqual(tasks[i + 1]['ansible.builtin.include_tasks'], 'active_kernel.yml')

    def test_prepare_both_kernels_with_one_series_package(self):
        self.assertIn('changed=0', self.play())
        calls = self.calls()
        self.assertIn(f'apt proxmox-headers-{RUNNING} proxmox-headers-{LATEST} proxmox-headers-6.8\n', calls)
        for release in (RUNNING, LATEST):
            self.assertIn(f'dkms autoinstall -k {release}', calls)
            self.assertIn(f'depmod -a {release}', calls)
        self.assertIn(f'modinfo -k {LATEST} -n nvidia-current-uvm', calls)

    def test_check_is_read_only_and_honors_explicit_boot_target(self):
        self.assertIn('changed=0', self.play(check=True, kernel_target=RUNNING))
        calls = self.calls()
        self.assertIn('dpkg-query -W -f=${Status} proxmox-headers-6.8', calls)
        self.assertNotIn(LATEST, calls)
        for mutation in ('apt ', 'dkms autoinstall', 'depmod'):
            self.assertNotIn(mutation, calls)

    def test_running_only_legacy_prefix_and_tracking_opt_out(self):
        self.play(major='11', kernel_target='running', track_headers=False)
        self.assertIn(f'apt pve-headers-{RUNNING}\n', self.calls())
        self.assertNotIn(LATEST, self.calls())

    def test_unknown_boot_image_fails_before_apt(self):
        self.assertIn('Cannot select', self.play(kernel_target='6.8.1-999-pve', expected=2))
        self.assertNotIn('apt ', self.calls())

    def test_apt_and_dkms_errors_are_fatal(self):
        self.assertIn('Header installation failed', self.play(fail='apt', expected=2))
        self.assertNotIn('autoinstall', self.calls())
        self.assertIn('dkms', self.play(fail='build', expected=2))
        self.assertNotIn('depmod', self.calls())
        self.assertIn('depmod', self.play(fail='index', expected=2))
        self.assertNotIn('modinfo', self.calls())

    def test_missing_target_headers_block_dkms(self):
        (self.root / 'modules' / LATEST / 'build/Makefile').unlink()
        self.assertIn(f'{LATEST}/build/Makefile', self.play(expected=2))
        self.assertNotIn('autoinstall', self.calls())

    def test_only_previous_kernel_has_dkms_installed(self):
        status = self.root / 'status'
        status.write_text(status.read_text().replace(f'{LATEST}, x86_64: installed', f'{LATEST}, x86_64: built'))
        self.assertIn(f'not installed for {LATEST}', self.play(check=True, expected=2))

    def test_unrelated_modules_never_substitute_for_core_or_uvm(self):
        target = self.root / 'modules' / LATEST
        (target / 'nvidiafb.ko').touch()
        (target / 'nvidia-current-uvm.ko').unlink()
        self.assertIn('Cannot resolve nvidia-current-uvm', self.play(check=True, expected=2))
        (target / 'nvidia-current.ko').unlink()
        self.assertIn('Cannot resolve an NVIDIA core', self.play(check=True, expected=2))

    def test_wrong_kernel_or_held_series_package_fails_read_only_check(self):
        self.assertIn('wrong vermagic', self.play(check=True, fail='magic', expected=2))
        self.assertIn('missing, held or unconfigured', self.play(check=True, fail='held', expected=2))

    def test_mixed_driver_versions_fail(self):
        target = self.root / 'modules' / LATEST
        (target / 'nvidia-current.ko').write_text('555.0')
        self.assertIn('do not match', self.play(check=True, expected=2))
        (target / 'nvidia-current-uvm.ko').write_text('555.0')
        self.assertIn('versions differ', self.play(check=True, expected=2))


if __name__ == '__main__':
    unittest.main()
