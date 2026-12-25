"""Exercise storage checks and PVE bind planning without mounting anything."""

import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ansible.errors import AnsibleFilterError
import yaml

ROOT = Path(__file__).resolve().parents[1]
CHECK = runpy.run_path(str(ROOT / "roles/model_nfs/files/check_mount.py"))["inspect"]
VERIFY = runpy.run_path(str(ROOT / "roles/ct_runtime_chonkcpp/files/preflight.py"))["verify_storage"]
PLAN = runpy.run_path(str(ROOT / "plugins/filter/model_mount.py"))["model_bind_required"]
SRC = "nas.example.invalid:/export"
HOST = "/mnt/bindmounts/models"
CT = "/mnt/models"


class StorageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name).resolve()
        self.row = dict(target=str(self.path), source=SRC, fstype="nfs4", options="ro,vers=4.1,hard")

    def test_fresh_and_existing_mount(self):
        CHECK(self.path, SRC, "ro", [], [])
        CHECK(self.path, SRC, "ro", [self.row], [self.row], True, "4.1")
        CHECK(self.path, SRC, "ro", [self.row], [], True, "4")
        with self.assertRaisesRegex(SystemExit, "Expected NFS 3"):
            CHECK(self.path, SRC, "ro", [self.row], [], True, "3")
        CHECK(self.path, SRC, "rw", [dict(self.row, options="rw,hard")], [], True)
        with self.assertRaisesRegex(SystemExit, "Expected"):
            CHECK(self.path, SRC, "ro", [], [self.row], True)
        with self.assertRaisesRegex(SystemExit, "not rw"):
            CHECK(self.path, SRC, "rw", [self.row], [])

    def test_refuse_to_hide_local_files_or_follow_symlinks(self):
        (self.path / ".hidden").touch()
        with self.assertRaisesRegex(SystemExit, "hide"):
            CHECK(self.path, SRC, "ro", [], [])
        link = self.path / "link"
        link.symlink_to(self.path)
        with self.assertRaisesRegex(SystemExit, "Symlinks"):
            CHECK(link, SRC, "ro", [], [])

    def test_refuse_conflicting_mounts_and_fstab(self):
        for rows in ([dict(self.row, source="other:/share")], [dict(self.row, fstype="ext4")],
                     [self.row, self.row]):
            with self.assertRaises(SystemExit):
                CHECK(self.path, SRC, "ro", rows, [])
            with self.assertRaises(SystemExit):
                CHECK(self.path, SRC, "ro", [], rows)

    @unittest.skipUnless(Path("/proc").is_mount(), "needs a separate test filesystem")
    def test_guest_rejects_wrong_export_or_mode_at_startup(self):
        mount = Path("/proc")
        with patch("subprocess.run") as run:
            for args in ({}, {"source": "other:/export"}, {"target": "/"},
                         {"fstype": "ext4"}, {"options": "rw,hard"}):
                row = dict(self.row, target=str(mount))
                row.update(args)
                run.return_value.stdout = json.dumps({"filesystems": [row]})
                if args:
                    with self.assertRaisesRegex(SystemExit, "Expected"):
                        VERIFY(mount, mount, SRC, True)
                else:
                    VERIFY(mount, mount, SRC, True)

    def test_slot_and_path_conflicts(self):
        self.assertTrue(PLAN("mp0: /media,mp=/media", "mp1", HOST, CT, True))
        self.assertFalse(PLAN(f"mp1: volume={HOST},ro=1,mp={CT}", "mp1", HOST, CT, True))
        self.assertFalse(PLAN(f"mp1: {HOST},mp={CT}", "mp1", HOST, CT, False))
        for config in (f"mp1: {HOST},mp={CT}", f"mp1: /other,mp={CT},ro=1",
                       "mp0: /src,mp=/mnt", "mp0: /src,mp=/mnt/models/sub", "mp2: /src,mp=/mnt/models",
                       "lxc.mount.entry: /src mnt/models none bind,create=dir"):
            with self.assertRaises(AnsibleFilterError):
                PLAN(config, "mp1", HOST, CT, True)


class MountDiagnosticTests(unittest.TestCase):
    profile = "lxc-9001_</var/lib/lxc>"
    audit = ('audit: apparmor="DENIED" operation="mount" profile="lxc-9001_</var/lib/lxc>" '
             'name="/mnt/models/" comm="mount.nfs" fstype="nfs" srcname="nas.example.invalid:/export"')

    def test_exact_match_only(self):
        match = runpy.run_path(str(ROOT / "roles/model_nfs/files/diagnose_mount.py"))["denied"]
        self.assertTrue(match(self.audit, self.profile, CT, SRC))
        for token in ("DENIED", 'operation="mount"', "9001", "/mnt/models", 'fstype="nfs"', SRC):
            self.assertFalse(match(self.audit.replace(token, "other"), self.profile, CT, SRC), token)

    def test_rescue_confirmed_and_unreadable_dmesg(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            role = root / "collections/ansible_collections/ktooi/pve_inference/roles/model_nfs"
            shutil.copytree(ROOT / "roles/model_nfs", role)
            play = root / "play.yml"
            play.write_text("- hosts: localhost\n  gather_facts: false\n  roles: [ktooi.pve_inference.model_nfs]\n")
            tasks = role / "tasks/main.yml"
            steps = yaml.safe_load(tasks.read_text())
            rescue = next(i for i, task in enumerate(steps) if "rescue" in task)
            steps[rescue]["block"] = [{"ansible.builtin.fail": {"msg": "access denied by server"}}]
            tasks.write_text(yaml.safe_dump(steps[rescue-1:rescue+1]))
            probe = role / "files/diagnose_mount.py"
            probe.write_text(probe.read_text().replace("profile = current_profile()", f"profile = {self.profile!r}"))
            command = root / "dmesg"
            for response, expected in ((f"echo '{self.audit}'", "denied this NFS mount locally"),
                                       ("exit 1", "No matching local AppArmor denial")):
                command.write_text('#!/bin/sh\ntest "$2" = --since || exit 1\necho private-audit-line\n' + response)
                command.chmod(0o755)
                result = subprocess.run(
                    ["ansible-playbook", "-i", "localhost,", "-c", "local", str(play),
                     "-e", json.dumps(dict(model_nfs_path=CT, model_nfs_src=SRC, ansible_python_interpreter=sys.executable))],
                    env=dict(os.environ, ANSIBLE_HOME=str(root / "ansible"), PATH=f"{root}:{os.environ['PATH']}",
                             ANSIBLE_COLLECTIONS_PATH=str(root / "collections"), ANSIBLE_NOCOLOR="1"),
                    text=True, capture_output=True, timeout=60)
                log = result.stdout + result.stderr
                self.assertEqual(result.returncode, 2, log)
                self.assertIn(expected, log)
                self.assertIn("access denied by server", log)
                self.assertIn("ct_instance_allow_nfs_mount", log)
                self.assertNotIn("private-audit-line", log)


class HostPlayTests(unittest.TestCase):
    def test_bind_in_maintenance_window_and_reapply(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            col = root / "collections/ansible_collections/ktooi/pve_inference"
            role = col / "roles/ct_instance"
            shutil.copytree(ROOT / "roles/ct_instance", role)
            (col / "plugins").symlink_to(ROOT / "plugins")
            # Keep the real decisions and rendering. Substitute all privileged operations.
            nfs = col / "roles/model_nfs/tasks"
            nfs.mkdir(parents=True)
            (nfs / "main.yml").write_text("- ansible.builtin.assert:\n    that: model_nfs_src == '" + SRC + "'\n")
            tasks = role / "tasks/model_nfs.yml"
            data = yaml.safe_load(tasks.read_text().replace("/etc/systemd/system", str(root)))
            tasks.write_text(yaml.safe_dump([t for t in data if "ansible.builtin.systemd_service" not in t]))
            pct = root / "pct"
            pct.write_text("""#!/bin/sh
set -eu
cd "$(dirname "$0")"
case "$1" in
    config) cat config ;;
    status) cat status ;;
    set) printf '%s: %s\\n' "$3" "$4" | cut -c3- >>config ;;
    exec) echo "$@" >checked ;;
    *) exit 1 ;;
esac
""")
            pct.chmod(0o755)
            config = root / "config"
            config.write_text("hostname: fixture\n")
            status = root / "status"
            inventory = root / "hosts"
            inventory.write_text("[pve_hosts]\npve-test ansible_connection=local\n")
            values = dict(ansible_become=False, ansible_python_interpreter=sys.executable,
                          ct_instance_model_vmid=9001, ct_instance_model_slot="mp1", ct_instance_model_host_path=HOST,
                          ct_runtime_chonkcpp_model_mount=CT, ct_runtime_chonkcpp_nfs_src=SRC)

            def play(success=True, book="chonkcpp_storage.yml"):
                result = subprocess.run(
                    ["ansible-playbook", "-i", str(inventory), str(ROOT / "playbooks" / book),
                     "-e", json.dumps(values)], timeout=60, text=True, capture_output=True,
                    env=dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", ANSIBLE_HOME=str(root / "ansible"),
                             ANSIBLE_COLLECTIONS_PATH=str(root / "collections"), ANSIBLE_NOCOLOR="1"))
                log = result.stdout + result.stderr
                self.assertEqual(result.returncode == 0, success, log)
                return log

            status.write_text("status: running\n")
            self.assertIn("Schedule a shutdown", play(False))
            self.assertNotIn("mp1:", config.read_text())
            status.write_text("status: stopped\n")
            play()
            self.assertIn(f"mp1: {HOST},mp={CT},ro=1", config.read_text())
            guard = (root / "pve-container@9001.service.d/model-nfs.conf").read_text()
            self.assertIn(f"RequiresMountsFor={HOST}", guard)
            self.assertIn(f"-S {SRC} -t nfs,nfs4 -O ro", guard)
            status.write_text("status: running\n")
            self.assertIn("changed=0", play())
            self.assertEqual(config.read_text().count("mp1:"), 1)
            self.assertIn(f"-M {CT} -S {SRC}", (root / "checked").read_text())
            values["ct_runtime_chonkcpp_nfs_mount_in_ct"] = True
            self.assertIn("For direct CT mounts", play(False))

            # The common play must recognize the same binding without any chonk.cpp variables.
            values = {k: v for k, v in values.items() if not k.startswith("ct_runtime_chonkcpp_")}
            values["ct_model_nfs"] = dict(src=SRC, path=CT)
            self.assertIn("changed=0", play(book="model_storage.yml"))
            values["ct_instance_model_target"] = "/mnt/other"
            self.assertIn("without low-level overrides", play(False, "model_storage.yml"))
            self.assertEqual(config.read_text().count("mp1:"), 1)
