"""Render each runtime's real supervision inputs without touching systemd or a GPU."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
SUPERVISION = "ct_runtime_supervision"
FQCN = "ktooi.pve_inference."


class SupervisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="supervision-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        collection = self.root / "collections/ansible_collections/ktooi/pve_inference"
        self.roles = collection / "roles"
        self.roles.mkdir(parents=True)
        (collection / "plugins").symlink_to(ROOT / "plugins")
        shared = self.roles / SUPERVISION
        shutil.copytree(ROOT / "roles" / SUPERVISION, shared)
        # The integration hooks must pass the correct role-scoped variables. Render
        # real templates through Ansible, replacing privileged operations only.
        (shared / "tasks/main.yml").write_text("""---
- ansible.builtin.import_tasks: validate.yml
- ansible.builtin.assert:
    that:
      - ct_runtime_supervision_policy.watchdog_enabled == expect_watchdog
      - ct_runtime_supervision_gpu == (expect_ids is not none)
      - ct_runtime_supervision_target.profile == expect_profile
      - ct_runtime_supervision_service == expect_service
      - (expect_ids is none) == ('ExecStartPre=' not in startup)
      - expect_ids is none or ('--wait ' ~ expect_wait ~ ' 5 ' ~ expect_ids) in startup
      - ('--vmm' in startup) == (expect_profile == 'strata')
      - expect_profile in watchdog
      - expect_service in watchdog
      - ('0.0.0.0' not in watchdog)
      - ('OnUnitInactiveSec=30s' in timer)
    success_msg: Verified runtime supervision profile
  vars:
    startup: "{{ lookup('ansible.builtin.template', 'startup.conf.j2') }}"
    watchdog: "{{ lookup('ansible.builtin.template', 'watchdog.service.j2') }}"
    timer: "{{ lookup('ansible.builtin.template', 'watchdog.timer.j2') }}"
""")

    def runtime(self, name, ids=None, service=None, policy=None, watchdog=True, **settings):
        role = "ct_runtime_" + name
        fixture = self.roles / role
        if not fixture.exists():
            shutil.copytree(ROOT / "roles" / role, fixture)
            main = fixture / "tasks/main.yml"
            source = yaml.safe_load(main.read_text())
            service_tasks = fixture / "tasks/service.yml"
            if service_tasks.exists():
                source += yaml.safe_load(service_tasks.read_text())
            hooks = [t for t in source
                     if t.get("ansible.builtin.include_role", {}).get("name") == FQCN + SUPERVISION]
            self.assertEqual(len(hooks), 2, name)
            main.write_text(yaml.safe_dump(hooks))
        profile = {"muse_inference": "muse", "merlin": "vllm"}.get(name, name)
        values = {role + "_" + k: v for k, v in settings.items()}
        values.update(expect_profile=profile, expect_service=service or name + ".service",
                      expect_watchdog=watchdog, expect_ids=ids, expect_wait=(policy or {}).get("gpu_wait_timeout", 120))
        if policy is not None:
            values[SUPERVISION] = policy
        return {"ansible.builtin.include_role": {"name": FQCN + role}, "vars": values}

    def play(self, tasks, success=True):
        playbook = self.root / "play.yml"
        playbook.write_text(yaml.safe_dump([dict(hosts="localhost", gather_facts=False, tasks=tasks)]))
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook)],
            env=dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_HOME=str(self.root / "ansible"),
                     ANSIBLE_COLLECTIONS_PATH=str(self.root / "collections")),
            capture_output=True, text=True, timeout=100)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def test_profiles_and_cuda_selection(self):
        enabled = dict(gpu_check_enabled=True, watchdog_enabled=True, gpu_wait_timeout=47)
        cases = [
            self.runtime("merlin", "0 1 2 3"),
            self.runtime("merlin", "3 2 1 0", gpu_ids=[3, 2, 1, 0], policy=enabled),
            self.runtime("strata", "1 3", service="strata-nemochonk.service", gpu_ids=[1, 3]),
            self.runtime("muse_inference", service="muse-inference.service"),
            self.runtime("muse_inference", "0", service="muse-inference.service", policy=enabled),
            self.runtime("chonkcpp", "2", policy=enabled, gpu_index=2),
            self.runtime("sdcpp", "3 0 1", policy=enabled, backend="cuda3", min_cuda_devices=2),
            self.runtime("sdcpp", policy=enabled, cuda=False),
            self.runtime("vllm", "0 1 2 3", policy=enabled, tensor_parallel_size=2, pipeline_parallel_size=2),
            self.runtime("vllm", policy=enabled, device="rocm"),
            self.runtime("vllm", policy=enabled, device="cpu"),
            self.runtime("sglang", "0 1", policy=enabled, tensor_parallel_size=2),
            self.runtime("ollama", policy=dict(watchdog_enabled=True)),
            self.runtime("tgi", "0 1", policy=dict(enabled, gpu_min_devices=2)),
            self.runtime("vllm", policy={}, watchdog=False),
        ]
        output = self.play(cases)
        self.assertEqual(output.count("Verified runtime supervision profile"), len(cases), output)

    def test_opt_in_runtimes_leave_unconfigured_services_alone(self):
        cases = [self.runtime(name) for name in ("chonkcpp", "vllm", "sdcpp", "sglang", "tgi", "ollama")]
        output = self.play(cases)
        self.assertNotIn("Verified runtime supervision profile", output)

    def test_install_and_remove_vllm_dropin(self):
        shared = self.roles / SUPERVISION
        # Use the actual file tasks with a disposable systemd tree and mocked unit operations.
        shutil.copyfile(ROOT / "roles" / SUPERVISION / "tasks/main.yml", shared / "tasks/main.yml")
        for path in [shared / "vars/main.yml", *shared.glob("tasks/*.yml")]:
            content = path.read_text().replace("/etc/pve-inference", f"{self.root}/probes")
            content = content.replace("/etc/systemd/system/", f"{self.root}/").replace("/run/", f"{self.root}/run/")
            if path.parent.name == "tasks":
                tasks = yaml.safe_load(content)
                for step in tasks:
                    for task in step.get("block", [step]):
                        for action in ("file", "template", "copy"):
                            options = task.get("ansible.builtin." + action, {})
                            options.pop("owner", None)
                            options.pop("group", None)
                        if "ansible.builtin.systemd_service" in task:
                            task["ansible.builtin.debug"] = {"msg": task.pop("ansible.builtin.systemd_service")}
                content = yaml.safe_dump(tasks)
            path.write_text(content)
        service = self.root / "inference.service"
        service.write_text("[Service]\nExecStartPre=/usr/bin/true\nExecStart=/usr/bin/true\n")
        dropin = self.root / "inference.service.d"
        dropin.mkdir()
        other = dropin / "10-other.conf"
        other.write_text("[Service]\nEnvironment=TEST=1\n")
        config = dropin / "50-pve-inference.conf"
        timer = self.root / "inference-watchdog.timer"
        watchdog = self.root / "inference-watchdog.service"
        scripts = self.root / "probes/inference"
        policy = dict(gpu_check_enabled=True, watchdog_enabled=True, gpu_wait_timeout=90, start_limit_burst=4)
        runtime = self.runtime("vllm", policy=policy, service_name=service.name, tensor_parallel_size=2)
        scripts.parent.mkdir(mode=0o750)
        self.play([runtime])
        self.assertEqual(scripts.parent.stat().st_mode & 0o777, 0o711)
        self.assertIn("--wait 90 5 0 1", config.read_text())
        self.assertIn("TimeoutStartSec=120s", config.read_text())
        self.assertIn("StartLimitBurst=4", config.read_text())
        self.assertIn("inference.service 127.0.0.1", watchdog.read_text())
        self.assertIn("vllm", watchdog.read_text())
        self.assertTrue((scripts / "check_cuda.py").exists())
        if shutil.which("systemd-analyze"):
            subprocess.run(["systemd-analyze", "--user", "verify", service, watchdog, timer], check=True,
                           env=dict(os.environ, XDG_RUNTIME_DIR=str(self.root)))
        self.assertIn("changed=0", self.play([runtime]))
        disabled = self.runtime("vllm", policy=dict(gpu_check_enabled=False, watchdog_enabled=False),
                                service_name=service.name)
        self.assertIn('"state": "stopped"', self.play([disabled]))
        for managed in (timer, watchdog, config, scripts / "check_cuda.py", scripts / "watchdog.py"):
            self.assertFalse(managed.exists(), managed)
        self.assertTrue(other.exists())
        self.assertIn("ExecStartPre=/usr/bin/true", service.read_text())
        self.assertIn("changed=0", self.play([disabled]))

    def test_invalid_policy_or_unit_fails_early(self):
        for values in (dict(policy={"watchdog_timeout": True}), dict(policy={"gpu_wait_interval": 0}),
                       dict(policy={"gpu_wait_timout": 1}), dict(policy={}, service_name="../unsafe.service")):
            with self.subTest(values=values):
                output = self.play([self.runtime("vllm", **values)], success=False)
                self.assertIn("assertion", output)


if __name__ == "__main__":
    unittest.main()
