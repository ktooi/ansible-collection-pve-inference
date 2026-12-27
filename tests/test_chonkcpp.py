"""Exercise real Ansible tasks with a tiny release bundle, GGUF files and HTTP API."""

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/ct_runtime_chonkcpp"
PROBE = runpy.run_path(str(ROLE / "files/preflight.py"))
BUNDLE = yaml.safe_load((ROLE / "vars/main.yml").read_text())["ct_runtime_chonkcpp_bundle"]


def artifact(name, data):
    return dict(name=name, size=len(data), sha256=hashlib.sha256(data).hexdigest())


def bundle():
    files = {
        "bin/llama-server": b"""#!/bin/sh
[ "$CUDA_DEVICE_ORDER" = PCI_BUS_ID ] || exit 2
[ "$1" = --list-devices ] && [ "$CUDA_VISIBLE_DEVICES" = 2 ] || exit 2
echo '  CUDA0: fixture'
""",
        "chonk_launch.py": b"""import sys
assert '--dry-run' in sys.argv and '--json' in sys.argv
assert sys.argv[sys.argv.index('--ctx') + 1] == '524288'
""",
    }
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{BUNDLE}/{name}")
            info.size = len(data)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(data))
    return stream.getvalue()


class ChonkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="chonk-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mount = self.root / "mount"
        self.mount.mkdir()
        self.model = self.mount / "models"
        self.model.mkdir()
        self.unit = self.root / "chonkcpp.service"
        self.web = {"/release.tar.gz": bundle(), "/model.gguf": b"GGUF target", "/mtp.gguf": b"GGUF draft"}
        self.calls = []
        self.context = 524288
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, data):
                is_binary = isinstance(data, bytes)
                payload = data if is_binary else json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream" if is_binary else "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def authorized(self):
                key = fixture.values["ct_runtime_chonkcpp_api_key"]
                return self.headers.get("Authorization") == (f"Bearer {key}" if key else None)

            def do_GET(self):
                fixture.calls.append(self.path)
                if self.path in fixture.web:
                    if self.headers.get("Authorization"):
                        return self.send_error(403)
                    self.reply(fixture.web[self.path])
                elif self.path == "/health":
                    self.reply({"status": "ok"})
                elif not self.authorized():
                    self.send_error(401)
                elif self.path == "/props":
                    self.reply(dict(total_slots=1, model_path=str(fixture.model / "model.gguf"),
                                    default_generation_settings=dict(n_ctx=fixture.context)))
                elif self.path == "/v1/models":
                    self.reply({"data": [{"id": "nemochonk-nano"}]})
                else:
                    self.send_error(404)

            def do_POST(self):
                fixture.calls.append(self.path)
                if not self.authorized():
                    return self.send_error(401)
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path != "/v1/chat/completions" or data["model"] != "nemochonk-nano":
                    return self.send_error(400)
                self.reply({"choices": [{"message": {"content": "OK"}}]})

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_port
        url = f"http://127.0.0.1:{port}"
        self.values = yaml.safe_load((ROOT / "examples/chonkcpp/nemochonk-nano-512k.yml").read_text())
        self.values.update(
            ansible_become=False, ansible_python_interpreter=sys.executable,
            ansible_facts=dict(distribution="Ubuntu", distribution_major_version="24", architecture="x86_64"),
            ct_runtime_chonkcpp_mirror_url=url + "/", ct_runtime_chonkcpp_port=port,
            ct_runtime_chonkcpp_home=str(self.root / "home"), ct_runtime_chonkcpp_install_dir=str(self.root / "opt"),
            ct_runtime_chonkcpp_model_mount=str(self.mount), ct_runtime_chonkcpp_model_dir=str(self.model),
            ct_runtime_chonkcpp_gpu_index=2, ct_runtime_chonkcpp_storage_reserve_gib=0,
            ct_runtime_chonkcpp_model=artifact("model.gguf", self.web["/model.gguf"]),
            ct_runtime_chonkcpp_draft=artifact("mtp.gguf", self.web["/mtp.gguf"]),
            ct_runtime_chonkcpp_archive_url=url + "/release.tar.gz",
            ct_runtime_chonkcpp_archive_sha256=hashlib.sha256(self.web["/release.tar.gz"]).hexdigest(),
            ct_runtime_chonkcpp_api_key="fixture-private-key", ct_runtime_chonkcpp_readiness_retries=1)
        # Isolate host-specific probes and privileged tasks in a private collection.
        collection = self.root / "collections/ansible_collections/ktooi/pve_inference"
        role = collection / "roles/ct_runtime_chonkcpp"
        shutil.copytree(ROLE, role)
        shutil.copytree(ROOT / "roles/ct_model_artifacts", collection / "roles/ct_model_artifacts")
        (collection / "plugins").symlink_to(ROOT / "plugins")
        common = collection / "roles/ct_runtime_common/tasks"
        common.mkdir(parents=True)
        (common / "main.yml").write_text("[]\n")
        for path in (collection / "roles").glob("*/tasks/*.yml"):
            content = path.read_text().replace("[mountpoint, -q,", "[test, -d,")
            path.write_text("\n".join(line for line in content.splitlines()
                                      if not line.strip().startswith(("owner:", "group:"))) + "\n")
        probe = role / "files/preflight.py"
        probe.write_text(probe.read_text()
                         .replace("    check_cpu()", "")
                         .replace("/sys/fs/cgroup/memory.max", str(self.root / "memory.max"))
                         .replace("    verify_storage(mount, directory, nfs_src, read_only)", "    assert mount.is_dir()")
                         .replace("    verify_storage(mount, directory, nfs_src, False)", "    assert mount.is_dir()"))
        service = role / "tasks/service.yml"
        steps = yaml.safe_load(service.read_text())
        for step in steps:
            if step.get("ansible.builtin.template", {}).get("src") == "chonkcpp.service.j2":
                step["ansible.builtin.template"]["dest"] = str(self.unit)
        service.write_text(yaml.safe_dump([s for s in steps if "ansible.builtin.systemd_service" not in s]))
        (role / "handlers/main.yml").write_text(
            "- name: Restart chonk.cpp\n  ansible.builtin.debug: {msg: 'restart requested'}\n")

    def play(self, success=True):
        playbook = self.root / "play.yml"
        playbook.write_text("- hosts: localhost\n  gather_facts: false\n  roles: [ktooi.pve_inference.ct_runtime_chonkcpp]\n")
        run = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook), "-e", json.dumps(self.values)],
            env=dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_HOME=str(self.root / "ansible"),
                     ANSIBLE_COLLECTIONS_PATH=str(self.root / "collections")),
            text=True, capture_output=True, timeout=90)
        log = run.stdout + run.stderr
        self.assertNotIn("fixture-private-key", log)
        self.assertEqual(run.returncode == 0, success, log)
        return log

    def test_repair_mtp_and_redeploy(self):
        self.values["ct_runtime_chonkcpp_mtp"] = True
        (self.model / "model.gguf").write_bytes(self.web["/model.gguf"])
        (self.model / "mtp.gguf").write_bytes(b"GGUF wrong")
        self.assertIn("restart requested", self.play())
        self.assertNotIn("/model.gguf", self.calls)
        self.assertIn("/mtp.gguf", self.calls)
        self.assertIn("/v1/chat/completions", self.calls)
        unit = self.unit.read_text()
        self.assertIn("CUDA_DEVICE_ORDER=PCI_BUS_ID", unit)
        self.assertIn(str(self.root / "opt" / BUNDLE / "chonk_launch.py"), unit)
        self.assertIn("--gpu-index 2", unit)
        self.assertIn("--draft " + str(self.model / "mtp.gguf"), unit)
        self.assertIn("--ctx 524288 --n-parallel 1", unit)
        self.assertIn("LLAMA_ARG_ALIAS=nemochonk-nano", unit)
        self.assertNotIn("fixture-private-key", unit)
        self.assertEqual((self.root / "opt/api-key").stat().st_mode & 0o777, 0o640)
        self.calls.clear()
        self.values["ct_runtime_chonkcpp_mirror_url"] = ""
        log = self.play()
        self.assertIn("changed=0", log)
        self.assertNotIn("restart requested", log)
        self.assertFalse(set(self.web).intersection(self.calls))

    def test_prestaged_without_api_key(self):
        self.values.update(ct_runtime_chonkcpp_mirror_url="", ct_runtime_chonkcpp_api_key="")
        self.assertIn("Set ct_runtime_chonkcpp_mirror_url", self.play(False))
        self.assertFalse(self.calls)
        (self.model / "model.gguf").write_bytes(self.web["/model.gguf"])
        self.play()
        self.assertNotIn("/model.gguf", self.calls)
        self.assertIn("/v1/chat/completions", self.calls)
        self.assertNotIn("LLAMA_ARG_API_KEY_FILE", self.unit.read_text())
        self.assertFalse((self.root / "opt/api-key").exists())

    def test_direct_nfs_consumes_prestaged_weights(self):
        nfs = self.root / "collections/ansible_collections/ktooi/pve_inference/roles/model_nfs/tasks"
        nfs.mkdir(parents=True)
        checks = yaml.safe_load((ROOT / "roles/model_nfs/tasks/main.yml").read_text())[:1]
        checks.append({"ansible.builtin.assert": {"that": [
            "model_nfs_src == 'nas:/export'", "model_nfs_path == ct_runtime_chonkcpp_model_mount",
            "model_nfs_read_only", "model_nfs_version == '4.2'"]}})
        (nfs / "main.yml").write_text(yaml.safe_dump(checks))
        self.values.update(ct_runtime_chonkcpp_nfs_src="nas:/export", ct_runtime_chonkcpp_nfs_mount_in_ct=True,
                           ct_runtime_chonkcpp_nfs_version="4.2", ct_runtime_chonkcpp_download_models=False)
        (self.model / "model.gguf").write_bytes(self.web["/model.gguf"])
        self.assertIn("Validate the NFS model export", self.play())
        self.assertNotIn("/model.gguf", self.calls)
        self.values["ct_runtime_chonkcpp_nfs_src"] = ""
        self.assertIn("Direct CT mounting requires", self.play(False))

    def test_no_download_even_with_mirror(self):
        self.values.update(ct_runtime_chonkcpp_download_models=False, ct_runtime_chonkcpp_mtp=True)
        (self.model / "model.gguf").write_bytes(self.web["/model.gguf"])
        self.assertIn("Model downloads are disabled", self.play(False))
        self.assertFalse(self.calls)
        self.assertFalse(self.unit.exists())

    def test_size_only_mode_and_startup_guard(self):
        self.values.update(ct_runtime_chonkcpp_download_models=False, ct_runtime_chonkcpp_verify_model_hash=False)
        self.values["ct_runtime_chonkcpp_model"].pop("sha256")
        path = self.model / "model.gguf"
        path.write_bytes(b"x" * len(self.web["/model.gguf"]))
        self.play()
        self.assertNotIn("/model.gguf", self.calls)
        self.assertIn("ExecStartPre=", self.unit.read_text())
        opt = self.root / "opt"
        cmd = [sys.executable, "-I", str(opt / "preflight.py"), "--start", str(opt / "model-storage.json")]
        subprocess.run(cmd, check=True)
        path.write_bytes(b"short")
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        self.assertIn("Missing or invalid GGUF", self.play(False))
        self.assertNotIn("/model.gguf", self.calls)

    def test_size_only_download_rejects_truncation(self):
        self.values.update(ct_runtime_chonkcpp_verify_model_hash=False, ct_runtime_chonkcpp_download_models=True)
        path = self.model / "model.gguf"
        path.write_bytes(b"old")
        self.web["/model.gguf"] = b"short"
        self.assertIn("Incomplete model.gguf", self.play(False))
        self.assertEqual(path.read_bytes(), b"old")
        self.assertFalse((self.model / ".model.gguf.part").exists())
        self.web["/model.gguf"] = b"same length"
        self.play()
        self.assertEqual(path.read_bytes(), self.web["/model.gguf"])

    def test_nfs_stream_checks_hash_and_preserves_old_file(self):
        self.values.update(ct_runtime_chonkcpp_nfs_src="nas:/export", ct_runtime_chonkcpp_nfs_read_only=False,
                           ct_runtime_chonkcpp_download_models=True)
        path = self.model / "model.gguf"
        path.write_bytes(b"old")
        original = self.web["/model.gguf"]
        self.web["/model.gguf"] = b"x" * len(original)
        self.assertIn("SHA-256 mismatch", self.play(False))
        self.assertEqual(path.read_bytes(), b"old")
        self.web["/model.gguf"] = original
        self.play()
        self.assertEqual(path.read_bytes(), original)
        self.assertIn("nas:/export", (self.root / "opt/model-storage.json").read_text())

    def test_size_only_skips_reading_contents(self):
        f = self.values["ct_runtime_chonkcpp_model"]
        path = self.model / f["name"]
        path.write_bytes(self.web["/model.gguf"])
        with patch.object(hashlib, "sha256", side_effect=AssertionError("must not hash")):
            self.assertTrue(PROBE["matches"](path, f, False))

    def test_reject_short_context(self):
        self.context = 16384
        self.assertIn("smaller context", self.play(False))
        self.assertNotIn("--draft", self.unit.read_text())
        self.assertNotIn("/mtp.gguf", self.calls)
        self.assertNotIn("/v1/chat/completions", self.calls)

    def test_reject_bad_pin_before_extracting_or_fetching_weights(self):
        self.values["ct_runtime_chonkcpp_archive_sha256"] = "a" * 64
        self.play(False)
        self.assertEqual(self.calls, ["/release.tar.gz"])
        self.assertFalse(self.unit.exists())

    def test_invalid_declarations(self):
        self.values["ct_runtime_chonkcpp_model"]["name"] = "../bad.gguf"
        self.assertIn("GGUF basename", self.play(False))
        self.assertFalse(self.calls)

    def test_cuda_failure_precedes_model_download(self):
        self.values["ct_runtime_chonkcpp_gpu_index"] = 1
        self.assertIn("List devices visible", self.play(False))
        self.assertEqual(self.calls, ["/release.tar.gz"])
        self.assertFalse(self.unit.exists())

    def test_memory_cap(self):
        files = [self.values["ct_runtime_chonkcpp_model"]]
        limit = self.root / "memory.max"
        limit.write_text("max")
        PROBE["check_limits"](files, limit)
        limit.write_text("1073741824")
        with self.assertRaisesRegex(SystemExit, "CT memory.max"):
            PROBE["check_limits"](files, limit)

    def test_storage_guards(self):
        f = self.values["ct_runtime_chonkcpp_model"]
        with self.assertRaisesRegex(SystemExit, "separate model filesystem"):
            PROBE["plan"](self.root, self.model, [f], 0)
        with patch.dict(PROBE["plan"].__globals__, verify_storage=lambda *_: None):
            with self.assertRaisesRegex(SystemExit, "including reserve"):
                PROBE["plan"](self.root, self.model, [f], 10**9)
            (self.model / f["name"]).symlink_to(self.root / "missing")
            with self.assertRaisesRegex(SystemExit, "non-regular"):
                PROBE["plan"](self.root, self.model, [f], 0)
