"""Exercise the existing-CT path with local PVE CLI and lifecycle fixtures."""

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
ADD = runpy.run_path(str(ROOT / "plugins/filter/model_mount.py"))["nfs_mount_features"]


class PermissionTests(unittest.TestCase):
    def test_feature_lists(self):
        self.assertEqual(ADD(""), "mount=nfs")
        self.assertEqual(ADD("nesting=1,mount=cifs;nfs4,fuse=1"), "nesting=1,mount=cifs;nfs4;nfs,fuse=1")
        self.assertEqual(ADD("mount=cifs nfs,nesting=0"), "mount=cifs nfs,nesting=0")
        with self.assertRaises(AnsibleFilterError):
            ADD("mount=cifs,mount=nfs4")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "lxc/9001.conf"
        self.config.parent.mkdir()
        self.config.write_text("hostname: test\n")
        (self.root / "local").symlink_to(self.root / "node")
        (self.root / "node").mkdir()
        col = self.root / "collections/ansible_collections/ktooi/pve_inference"
        role = col / "roles/ct_instance"
        shutil.copytree(ROOT / "roles/ct_instance", role)
        (col / "plugins").symlink_to(ROOT / "plugins")
        for path in (role / "tasks").glob("*.yml"):
            path.write_text(path.read_text().replace("/etc/pve/", str(self.root) + "/"))
        main = role / "tasks/main.yml"
        tasks = yaml.safe_load(main.read_text())
        api = next(t["block"][0] for t in tasks if "rescue" in t)
        self.assertFalse(api.pop("community.proxmox.proxmox")["update"])
        api["ansible.builtin.fail"] = dict(msg="CT already exists")
        main.write_text(yaml.safe_dump(tasks, sort_keys=False))
        self.playbook = self.root / "play.yml"
        self.playbook.write_text("- hosts: localhost\n  gather_facts: false\n  roles: [ktooi.pve_inference.ct_instance]\n")
        self.values = dict(ansible_python_interpreter=sys.executable, ansible_become=False,
                           ct_instance_vmid=9001, ct_instance_node="node")
        self.effective = self.root / "effective"
        self.current = self.root / "current"
        self.effective.write_text(json.dumps(dict(digest="abc", features="nesting=1,mount=cifs")))
        self.current.write_text(self.effective.read_text())
        self.trace = self.root / "trace"
        self.trace.touch()
        for name in ("pvesh", "pct"):
            command = self.root / name
            command.write_text('''#!/bin/sh
set -eu
cd "$(dirname "$0")"
case "$1" in
    get) test "$2" = /nodes/node/lxc/9001/config
         if [ "$3" = --current ]; then cat current; else cat effective; fi ;;
    status) echo "status: $(cat status)" ;;
    set) test "$3" = --digest && test "$4" = abc && test "$5" = --features || exit 2
         printf '{"features":"%s","digest":"abc"}' "$6" >effective
         echo "$@" >>trace ;;
    reboot|stop|start) echo "$@" >>trace; cp effective current ;;
    *) exit 2 ;;
esac
''')
            command.chmod(0o755)
        (self.root / "status").write_text("running")

    def play(self, success=True, **kwargs):
        proc = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local", str(self.playbook),
             "-e", json.dumps({**self.values, **kwargs})],
            env=dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}", ANSIBLE_HOME=str(self.root / "ansible"),
                     ANSIBLE_COLLECTIONS_PATH=str(self.root / "collections"), ANSIBLE_NOCOLOR="1"),
            capture_output=True, text=True, timeout=60)
        log = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode == 0, success, log)
        return log

    def test_existing_ct_opt_in_pending_and_reapply(self):
        self.play()
        self.assertFalse(self.trace.read_text())
        self.values["ct_instance_allow_nfs_mount"] = True
        self.assertIn("pct pending 9001", self.play())
        self.assertEqual(self.trace.read_text(), "set 9001 --digest abc --features nesting=1,mount=cifs;nfs\n")
        self.values["ct_instance_restart_on_nfs_mount_change"] = True
        self.play()
        self.assertIn("changed=0", self.play())
        self.assertEqual(self.trace.read_text().splitlines()[1:], ["reboot 9001 --timeout 600"])

    def test_stopped_ct_stays_stopped(self):
        (self.root / "status").write_text("stopped")
        self.play(ct_instance_allow_nfs_mount=True, ct_instance_restart_on_nfs_mount_change=True)
        self.assertEqual(len(self.trace.read_text().splitlines()), 1)

    def test_no_overriding_privileges_or_profiles(self):
        for settings in (dict(unprivileged=1), dict(lxc=[["lxc.apparmor.profile", "unconfined"]])):
            self.effective.write_text(json.dumps(dict(settings, digest="abc")))
            self.assertIn("generated AppArmor profile", self.play(False, ct_instance_allow_nfs_mount=True))
            self.assertFalse(self.trace.read_text())

    def test_existing_gpu_entries_survive_pve_feature_updates(self):
        self.effective.write_text(json.dumps(dict(digest="abc", lxc=[["lxc.mount.entry", "/dev/nvidia0 dev/nvidia0 none bind"]])))
        self.play(ct_instance_allow_nfs_mount=True, ct_instance_enable_nvidia_passthrough=True,
                  ct_instance_nvidia_passthrough_block="lxc.mount.entry: /dev/nvidia0 dev/nvidia0 none bind")
        self.assertEqual(self.trace.read_text().splitlines(), ["set 9001 --digest abc --features mount=nfs"])
        self.assertNotIn("ANSIBLE MANAGED", self.config.read_text())

    def test_gpu_and_nfs_share_one_restart(self):
        self.config.write_text("hostname: test\n[pve:pending]\nfeatures: mount=nfs\n")
        self.play(ct_instance_allow_nfs_mount=True, ct_instance_restart_on_nfs_mount_change=True,
                  ct_instance_enable_nvidia_passthrough=True, ct_instance_nvidia_passthrough_block="lxc.test: yes")
        self.assertEqual(self.trace.read_text().splitlines()[1:], ["stop 9001", "start 9001"])
        self.assertIn("lxc.test: yes", self.config.read_text().split("[pve:pending]")[0])
