"""Exercise RelayVSR deployment with a local mirror and task API."""

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/ct_runtime_lightx2v"
STORAGE = runpy.run_path(str(ROLE / "files/storage.py"))
CATALOG = yaml.safe_load((ROLE / "vars/main.yml").read_text())["ct_runtime_lightx2v_catalog"]


class StorageTests(unittest.TestCase):
    def test_storage_guards(self):
        with tempfile.TemporaryDirectory() as d:
            mount = Path(d)
            directory = mount / "model"
            directory.mkdir()
            files = CATALOG["relayvsr_x2"]["files"]
            with self.assertRaisesRegex(SystemExit, "separate filesystem"):
                STORAGE["plan"](mount, directory, files, "mirror", 5)
            with self.assertRaisesRegex(SystemExit, "Missing or corrupt"):
                STORAGE["plan"](mount, directory, files, "local", 5)
            (directory / files[0]["name"]).symlink_to(mount / "missing")
            with self.assertRaisesRegex(SystemExit, "non-regular"):
                STORAGE["plan"](mount, directory, files, "local", 5)

    def test_reject_insufficient_space(self):
        with self.assertRaisesRegex(SystemExit, "including reserve"):
            STORAGE["check_space"](ROOT, CATALOG["relayvsr_x4"]["files"], 10**9)


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="lightx2v-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.install = self.root / "install"
        self.install.mkdir()
        self.mount = self.root / "models"
        self.mount.mkdir()
        self.requests = []
        self.web = {}
        self.reported_model = None
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                fixture.requests.append(self.path)
                fixture.task = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.respond({"task_id": "trial"})

            def do_GET(self):
                fixture.requests.append(self.path)
                if self.path == "/v1/service/status":
                    data = {"service_status": "busy", "queue_size": 2}
                elif self.path == "/v1/service/metadata":
                    data = dict(model_cls=fixture.reported_model or fixture.name, model_path=str(fixture.directory),
                                nproc_per_node=len(fixture.gpus))
                elif self.path == "/v1/tasks/trial/status":
                    data = dict(status="completed", save_result_path=fixture.task["save_result_path"])
                elif self.path == "/v1/tasks/trial/result":
                    data = b"video fixture"
                elif self.path in fixture.web:
                    data = fixture.web[self.path]
                else:
                    return self.send_error(404)
                self.respond(data)

            def respond(self, data):
                binary = isinstance(data, bytes)
                body = data if binary else json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream" if binary else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        # Keep privileged changes, real downloads and GPU access out of this private test collection.
        collection = self.root / "collections/ansible_collections/ktooi/pve_inference"
        role = collection / "roles/ct_runtime_lightx2v"
        shutil.copytree(ROLE, role)
        shutil.copytree(ROOT / "roles/ct_model_artifacts", collection / "roles/ct_model_artifacts")
        (collection / "plugins").symlink_to(ROOT / "plugins")
        common = collection / "roles/ct_runtime_common/tasks"
        common.mkdir(parents=True)
        (common / "main.yml").write_text("[]\n")
        (role / "tasks/install.yml").write_text("[]\n")
        (role / "handlers/main.yml").write_text(
            "- name: Restart LightX2V\n  ansible.builtin.debug: {msg: 'restart requested'}\n")
        for path in (collection / "roles").glob("*/tasks/*.yml"):
            content = path.read_text().replace("[mountpoint, -q,", "[test, -d,")
            content = content.replace("/etc/systemd/system/", str(self.install) + "/")
            path.write_text("\n".join(line for line in content.splitlines()
                                      if not line.strip().startswith(("owner:", "group:"))) + "\n")
        for filename in ("models", "service"):
            path = role / f"tasks/{filename}.yml"
            tasks = yaml.safe_load(path.read_text())
            path.write_text(yaml.safe_dump([task for task in tasks if not (
                "ansible.builtin.systemd_service" in task or task.get("become_user"))], sort_keys=False))
        probe = role / "files/storage.py"
        probe.write_text(probe.read_text().replace("if source != \"local\":", "if False:"))

    def select(self, scale, gpus):
        self.name = f"relayvsr_x{scale}"
        self.gpus = gpus
        model = json.loads(json.dumps(CATALOG[self.name]))
        self.directory = self.mount / model["repo"]
        self.directory.mkdir(parents=True, exist_ok=True)
        self.files = model["files"]
        for item in self.files:
            data = item["name"].encode()
            item.update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
            self.web[f"/mirror/{model['repo']}/{item['name']}"] = data
        values = yaml.safe_load((ROOT / f"examples/lightx2v/relayvsr-x{scale}.yml").read_text())
        values.update(ansible_become=False, ansible_python_interpreter=sys.executable,
                      ansible_facts=dict(distribution="Debian", distribution_major_version="13", architecture="x86_64"),
                      ct_runtime_lightx2v_model_mount=str(self.mount), ct_runtime_lightx2v_install_dir=str(self.install),
                      ct_runtime_lightx2v_mirror_url=f"http://127.0.0.1:{self.port}/mirror/",
                      ct_runtime_lightx2v_model=model, ct_runtime_lightx2v_gpu_indices=gpus,
                      ct_runtime_lightx2v_port=self.port, ct_runtime_lightx2v_reserve_gib=0,
                      ct_runtime_lightx2v_readiness_retries=1)
        values.pop("ct_runtime_lightx2v_cpu_offload")
        self.values = values

    def play(self, success=True):
        play = self.root / "play.yml"
        play.write_text("- hosts: localhost\n  gather_facts: false\n  roles: [ktooi.pve_inference.ct_runtime_lightx2v]\n")
        proc = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local", str(play), "-e", json.dumps(self.values)],
            text=True, capture_output=True, timeout=120,
            env=dict(os.environ, ANSIBLE_HOME=str(self.root / "ansible"),
                     ANSIBLE_COLLECTIONS_PATH=str(self.root / "collections"), ANSIBLE_NOCOLOR="1"))
        log = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode == 0, success, log)
        return log

    def test_repair_x2_and_converge(self):
        self.select(2, [1])
        for item in self.files:
            (self.directory / item["name"]).write_text(item["name"])
        (self.directory / "wan_x2.safetensors").write_bytes(b"x" * len("wan_x2.safetensors"))
        self.assertIn("restart requested", self.play())
        self.assertEqual(self.requests, ["/mirror/lightx2v/RelayVSR_X2/wan_x2.safetensors",
                                         "/v1/service/status", "/v1/service/metadata"])
        config = json.loads((self.install / "relayvsr.json").read_text())
        self.assertEqual(config["native_scale"], 2)
        self.assertTrue(config["cpu_offload"])
        self.assertEqual(config["offload_granularity"], "block")
        self.assertNotIn("parallel", config)
        unit = (self.install / "lightx2v.service").read_text()
        self.assertIn("CUDA_VISIBLE_DEVICES=1", unit)
        self.assertIn("--model_cls relayvsr_x2 --task sr", unit)
        self.assertNotIn("torch.distributed.run", unit)
        self.requests.clear()
        log = self.play()
        self.assertIn("changed=0", log)
        self.assertNotIn("restart requested", log)
        self.assertEqual(self.requests, ["/v1/service/status", "/v1/service/metadata"])

    def test_two_gpu_x4(self):
        self.select(4, [3, 1])
        self.play()
        self.assertEqual(set(self.requests[:2]), {"/mirror/kopper/RelayVSR/flash.safetensors",
                                                  "/mirror/kopper/RelayVSR/wan.safetensors"})
        config = json.loads((self.install / "relayvsr.json").read_text())
        self.assertEqual(config["parallel"], {"seq_p_size": 2, "seq_p_attn_type": "ulysses"})
        self.assertFalse(config["cpu_offload"])
        unit = (self.install / "lightx2v.service").read_text()
        self.assertIn("CUDA_VISIBLE_DEVICES=3,1", unit)
        self.assertIn("--nproc-per-node=2", unit)
        self.assertIn("--model_cls relayvsr_x4 --task sr", unit)

    def test_wrong_service(self):
        self.select(2, [0])
        self.reported_model = "relayvsr_x4"
        self.assertIn("unexpected model", self.play(False))

    def test_upscale_client(self):
        self.select(4, [0])
        output = self.root / "movie.mp4"
        command = [sys.executable, str(ROOT / "examples/lightx2v/upscale.py"), "/videos/input.mp4",
                   str(output), "--url", f"http://127.0.0.1:{self.port}/v1"]
        invalid = subprocess.run(command + ["--ratio", "5"], text=True, capture_output=True)
        self.assertNotEqual(invalid.returncode, 0)
        self.assertNotIn("/v1/tasks/video/", self.requests)
        subprocess.run(command, check=True, text=True, capture_output=True)
        self.assertEqual(self.task["video_path"], "/videos/input.mp4")
        self.assertEqual(self.task["sr_ratio"], 4)
        self.assertNotIn("size", self.task)
        self.assertEqual(output.read_bytes(), b"video fixture")

    def test_reject_bad_mirror_hash(self):
        self.select(2, [0])
        self.web["/mirror/lightx2v/RelayVSR_X2/wan_x2.safetensors"] = b"bad file"
        self.play(False)
        self.assertIn("/mirror/lightx2v/RelayVSR_X2/wan_x2.safetensors", self.requests)
        self.assertNotIn("/v1/service/status", self.requests)
        self.assertFalse((self.install / "lightx2v.service").exists())

    def test_invalid_gpus(self):
        for gpus in ([0, 0], [0, 1, 2], [-1]):
            with self.subTest(gpus=gpus):
                self.select(2, gpus)
                self.assertIn("Select one GPU", self.play(False))
                self.assertFalse(self.requests)
