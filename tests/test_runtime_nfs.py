"""Exercise shared NFS wiring without mounting an export or starting systemd."""

import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

from ansible.errors import AnsibleFilterError
import yaml


ROOT = Path(__file__).resolve().parents[1]
FILTERS = runpy.run_path(str(ROOT / "plugins/filter/model_mount.py"))
SHARE = dict(src="nas.example.invalid:/exports/models", path="/mnt/models")


class RuntimeNFSTests(unittest.TestCase):
    def test_unit_rejects_unsafe_or_ambiguous_settings(self):
        for change in [dict(path="/mnt/../models"), dict(path="/"), dict(src="nas:/a\n[Service]"),
                       dict(read_only="false"), dict(mount_in_ct=1), dict(version=4.1), dict(readonly=False)]:
            with self.subTest(change=change), self.assertRaises(AnsibleFilterError):
                FILTERS["model_nfs_unit"]({**SHARE, **change})
        unit = FILTERS["model_nfs_unit"]({**SHARE, "read_only": False})
        self.assertIn("RequiresMountsFor=/mnt/models", unit)
        self.assertIn("-M /mnt/models -S nas.example.invalid:/exports/models -t nfs,nfs4 -O rw", unit)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        collection = self.root / "collections/ansible_collections/ktooi/pve_inference"
        self.roles = collection / "roles"
        self.roles.mkdir(parents=True)
        (collection / "plugins").symlink_to(ROOT / "plugins")
        shutil.copytree(ROOT / "roles/model_nfs", self.roles / "model_nfs")
        # Keep the actual declaration and mount checks. Replace privileged operations.
        main = self.roles / "model_nfs/tasks/main.yml"
        steps = yaml.safe_load(main.read_text())
        main.write_text(yaml.safe_dump([*steps[:2], {"ansible.builtin.debug": {"msg": "mount requested"}}, steps[-1]]))
        self.live = self.root / "live"
        self.row = dict(target=SHARE["path"], source=SHARE["src"], fstype="nfs4", options="ro,vers=4.1,hard")
        self.live.write_text(json.dumps({"filesystems": [self.row]}))
        finder = self.root / "findmnt"
        finder.write_text(f"""#!/bin/sh
case " $* " in *" --fstab "*) exit 1 ;; esac
cat '{self.live}'
""")
        finder.chmod(0o755)

    def run_tasks(self, tasks, values, success=True):
        play = self.root / "play.yml"
        play.write_text(yaml.safe_dump([dict(hosts="localhost", gather_facts=False, tasks=tasks)]))
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local", str(play), "-e",
             json.dumps(dict(ansible_python_interpreter=sys.executable, ansible_become=False, **values))],
            capture_output=True, text=True, timeout=90,
            env=dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}", ANSIBLE_NOCOLOR="1",
                     ANSIBLE_HOME=str(self.root / "ansible"), ANSIBLE_COLLECTIONS_PATH=str(self.root / "collections")))
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode == 0, success, output)
        return output

    def test_guest_strategies_and_conflicts(self):
        tasks = [{"ansible.builtin.include_role": dict(name="ktooi.pve_inference.model_nfs", tasks_from="runtime")}]
        values = dict(ct_model_nfs=SHARE)
        self.assertNotIn("mount requested", self.run_tasks(tasks, values))
        direct = dict(ct_model_nfs=dict(SHARE, mount_in_ct=True), ansible_facts={"os_family": "Debian"})
        self.assertIn("mount requested", self.run_tasks(tasks, direct))
        log = self.run_tasks(tasks, dict(direct, model_nfs_src="other:/export"), False)
        self.assertIn("Configure the runtime mount with ct_model_nfs only", log)
        self.assertNotIn("mount requested", log)
        self.live.write_text(json.dumps({"filesystems": []}))
        self.assertIn("Expected nas.example.invalid:/exports/models mounted", self.run_tasks(tasks, values, False))
        self.live.write_text(json.dumps({"filesystems": [dict(self.row, source="other:/export")]}))
        self.assertIn("different mounted filesystem", self.run_tasks(tasks, values, False))

    def test_runtime_integration(self):
        tasks = []
        for runtime in ("vllm", "tgi", "sglang", "ollama", "sdcpp", "muse_inference", "merlin", "chonkcpp"):
            name = "ct_runtime_" + runtime
            role = self.roles / name
            shutil.copytree(ROOT / "roles" / name, role)
            main = role / "tasks/main.yml"
            hooks = [t for t in yaml.safe_load(main.read_text())
                     if t.get("ansible.builtin.include_role", {}).get("tasks_from") == "runtime"]
            self.assertEqual(len(hooks), 1, name)
            if runtime == "chonkcpp":
                hooks.append({"ansible.builtin.assert": {"that": [
                    "ct_runtime_chonkcpp_model_mount == ct_model_nfs.path",
                    "ct_runtime_chonkcpp_nfs_src == ct_model_nfs.src",
                    "ct_runtime_chonkcpp_nfs_read_only"]}})
            else:
                unit = "muse" if runtime == "muse_inference" else runtime
                hooks.append({"ansible.builtin.template": {"src": unit + ".service.j2", "dest": str(self.root / unit)}})
            main.write_text(yaml.safe_dump(hooks))
            tasks.append({"ansible.builtin.include_role": {"name": "ktooi.pve_inference." + name}})
        self.run_tasks(tasks, dict(ct_model_nfs=SHARE))
        for unit in ("vllm", "tgi", "sglang", "ollama", "sdcpp", "muse", "merlin"):
            rendered = (self.root / unit).read_text()
            self.assertIn("RequiresMountsFor=/mnt/models", rendered)
            self.assertIn("-M /mnt/models -S nas.example.invalid:/exports/models -t nfs,nfs4 -O ro", rendered)

    def test_ollama_uses_existing_store_without_reconciling_ownership(self):
        role = self.roles / "ct_runtime_ollama"
        shutil.copytree(ROOT / "roles" / role.name, role)
        main = role / "tasks/main.yml"
        steps = yaml.safe_load(main.read_text())
        # Keep the real NFS, access and directory decisions. Never run an ownership change.
        keep = [t for t in steps if "ct_model_nfs is defined" == t.get("when")]
        create = next(t for t in steps if t.get("ansible.builtin.file", {}).get("path")
                      == "{{ ct_runtime_ollama_serve_models_path }}")
        keep.append({"ansible.builtin.fail": {"msg": "unexpected directory change"}, "when": create["when"]})
        main.write_text(yaml.safe_dump(keep))
        runner = self.root / "runuser"
        runner.write_text('#!/bin/sh\ntest "$1 $2 $3 $4 $6" = "-u infer -- test /mnt/models/ollama"\n')
        runner.chmod(0o755)
        tasks = [{"ansible.builtin.include_role": {"name": "ktooi.pve_inference.ct_runtime_ollama"}}]
        values = dict(ct_model_nfs=SHARE, ct_runtime_ollama_serve_models_path="/mnt/models/ollama")
        self.assertIn("changed=0", self.run_tasks(tasks, values))
        values["ct_runtime_ollama_pull_model"] = True
        self.assertIn("disable pulls", self.run_tasks(tasks, values, False))
