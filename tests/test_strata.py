"""Exercise the Strata role with a local mirror and a stand-in HTTP engine."""

import hashlib
import http.server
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
from unittest.mock import patch

import yaml
from ansible.errors import AnsibleFilterError


ROOT = Path(__file__).resolve().parents[1]
validate_gguf = runpy.run_path(str(ROOT / "plugins/filter/strata.py"))["strata_gguf_files"]
ROLE = ROOT / "roles/ct_runtime_strata"
STORAGE = runpy.run_path(str(ROLE / "files/check_storage.py"))
PINS = yaml.safe_load((ROLE / "vars/main.yml").read_text())
MANIFEST = PINS["ct_runtime_strata_nemochonk_files"]


class StorageTests(unittest.TestCase):
    def test_snapshot(self):
        self.assertEqual(len(MANIFEST), 7)
        self.assertEqual(sum(f["size"] for f in MANIFEST), 63329284335)
        for entry in MANIFEST:
            self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")

    def test_qwen4_pins_and_hash_opt_out(self):
        shards = PINS["ct_runtime_strata_qwen4_files"]
        self.assertEqual(len(shards), 2)
        self.assertEqual(sum(f["size"] for f in shards), 36239364384)
        for entry in shards:
            self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.gguf"
            path.write_bytes(b"GGUF")
            entry = dict(size=4, sha256="0" * 64)
            self.assertFalse(STORAGE["matches"](path, entry, True))
            self.assertTrue(STORAGE["matches"](path, entry, False))
            path.write_bytes(b"bad")
            self.assertFalse(STORAGE["matches"](path, entry, False))
            link = path.with_suffix(".link")
            link.symlink_to(path)
            with self.assertRaisesRegex(SystemExit, "non-regular"):
                STORAGE["matches"](link, entry, False)

    def test_custom_manifest(self):
        single = [{"name": "variant.gguf"}]
        shards = [{"name": f"variant-{i:05d}-of-00003.gguf"} for i in range(1, 4)]
        for files in [single, shards, single + [{"name": "table.gguf"}]]:
            self.assertEqual(validate_gguf(files, False, False), files)
        for files in [[], "a.gguf", [{"name": "../a.gguf"}], [{"name": "bad.bin"}],
                      [{"name": "a.gguf", "size": True}], [{"name": "a.gguf", "hash": "oops"}],
                      single * 2, single + shards[:1], shards[1:], shards[::-1], shards[:-1]]:
            with self.subTest(files=files), self.assertRaises(AnsibleFilterError):
                validate_gguf(files, False, False)
        with self.assertRaisesRegex(AnsibleFilterError, "sha256"):
            validate_gguf(single, True, False)
        with self.assertRaisesRegex(AnsibleFilterError, "size"):
            validate_gguf(single, False, True)
        with self.assertRaisesRegex(AnsibleFilterError, "sha256"):
            validate_gguf([dict(name="a.gguf", size=2)], False, True)

    def test_reject_unmounted_and_short_on_space(self):
        with tempfile.TemporaryDirectory() as tmp:
            mount = Path(tmp)
            model = mount / "nano"
            with self.assertRaisesRegex(SystemExit, "separate filesystem"):
                STORAGE["plan"](mount, model, MANIFEST, 0)
            with patch.dict(STORAGE["plan"].__globals__, verify_mount=lambda *_: None):
                with self.assertRaisesRegex(SystemExit, "including reserve"):
                    STORAGE["plan"](mount, model, MANIFEST, 10**9)
                model.mkdir()
                (model / "bad.gguf").touch()
                with self.assertRaisesRegex(SystemExit, "Unexpected model"):
                    STORAGE["plan"](mount, model, MANIFEST, 0)
            self.assertFalse((model / "params.json").exists())


class StrataTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="strata-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        collection = self.root / "collections/ansible_collections/ktooi/pve_inference"
        role = collection / "roles/ct_runtime_strata"
        self.role = role
        self.supervision = collection / "roles/ct_runtime_supervision"
        shutil.copytree(ROOT / "roles/ct_runtime_supervision", self.supervision)
        self.nano_dropin = self.root / "strata-nemochonk.service.d/50-pve-inference.conf"
        shutil.copytree(ROLE, role)
        (collection / "plugins").symlink_to(ROOT / "plugins")
        common = collection / "roles/ct_runtime_common/tasks"
        common.mkdir(parents=True)
        (common / "main.yml").write_text("[]\n")
        # Avoid privileged operations in the disposable copy, retaining actual file and HTTP tasks.
        self.mount = self.root / "models"
        self.mount.mkdir()
        self.model = self.mount / "nano"
        self.unit = self.root / "strata.service"
        self.engine = self.root / "strata-nemochonk"
        self.engine.write_text("""#!/bin/sh
case "$1" in
  --help) echo 'safetensors --kv-init --served-model-name --serve [options]' >&2 ;;
  --model) test "$3" = --info && echo 'format: Safetensors (4 shard(s), 42 tensors)' ;;
  *) exit 2 ;;
esac
""")
        self.engine.chmod(0o755)
        (self.supervision / "files/check_cuda.py").write_text("import sys\nassert sys.argv[1:] == ['0', '1', '--vmm']\n")
        storage = role / "files/check_storage.py"
        storage.write_text(storage.read_text().replace("    verify_mount(mount, model)", "    assert mount.is_dir()"))
        model = role / "tasks/model.yml"
        model.write_text(model.read_text().replace("[mountpoint, -q,", "[test, -d,"))
        artifacts = collection / "roles/ct_model_artifacts"
        shutil.copytree(ROOT / "roles/ct_model_artifacts", artifacts)
        tasks = artifacts / "tasks/main.yml"
        tasks.write_text("\n".join(line for line in tasks.read_text().splitlines()
                                   if not line.strip().startswith(("owner:", "group:"))))
        service = role / "tasks/service.yml"
        steps = yaml.safe_load(service.read_text())
        template = next(t["ansible.builtin.template"] for t in steps if "ansible.builtin.template" in t)
        template.update(dest=str(self.unit))
        del template["owner"], template["group"]
        service.write_text(yaml.safe_dump([s for s in steps if "ansible.builtin.systemd_service" not in s]))
        self.service_dir = self.root / "settings"
        self.log = self.root / "logs/engine.log"
        # Render and remove the real helpers and timer in this fixture's tree.
        for path in (role / "tasks/startup.yml", self.supervision / "tasks/startup.yml",
                     self.supervision / "tasks/watchdog.yml"):
            content = path.read_text().replace("/etc/systemd/system/", str(self.root) + "/")
            content = content.replace("/run/", str(self.root) + "/")
            content = content.replace("/etc/logrotate.d/", str(self.root) + "/")
            def unprivileged(tasks):
                for step in tasks:
                    if "ansible.builtin.systemd_service" in step:
                        continue
                    if "block" in step:
                        step["block"] = list(unprivileged(step["block"]))
                    for module in ("copy", "template", "file"):
                        args = step.get("ansible.builtin." + module, {})
                        args.pop("owner", None)
                        args.pop("group", None)
                    yield step
            path.write_text(yaml.safe_dump(list(unprivileged(yaml.safe_load(content)))))
        (role / "handlers/main.yml").write_text(
            "- name: Restart Strata\n  ansible.builtin.debug: {msg: 'restart requested'}\n")

        self.files = {f["name"]: f["name"].encode() for f in MANIFEST}
        self.key = ""
        self.auth = []
        self.gets = []
        self.posts = []
        self.health = dict(status="ok", arch="nemochonk", model="nemochonk-nano", max_ctx=524288, gpus=2, mtp=False)
        fixture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def respond(self, data):
                payload = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream" if isinstance(data, bytes) else "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def authorized(self):
                auth = self.headers.get("Authorization")
                fixture.auth.append((self.path, auth))
                if fixture.key and auth != "Bearer " + fixture.key:
                    self.send_error(401)
                    return False
                return True

            def do_GET(self):
                if self.path == "/health":
                    self.respond(fixture.health)
                elif self.path == "/v1/models":
                    if self.authorized():
                        self.respond({"data": [{"id": fixture.health["model"]}]})
                else:
                    fixture.gets.append(self.path)
                    self.respond(fixture.files[self.path.lstrip("/")])

            def do_POST(self):
                if not self.authorized():
                    return
                fixture.posts.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.respond({"choices": [{"message": {"content": "OK"}}]})

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_port
        self.values = yaml.safe_load((ROOT / "examples/strata/nemochonk-nano-512k.yml").read_text())
        self.values.update(
            ansible_python_interpreter=sys.executable, ansible_become=False,
            ansible_facts=dict(distribution="Debian", distribution_major_version="13", architecture="x86_64"),
            ct_runtime_strata_files=[dict(name=k, size=len(v), sha256=hashlib.sha256(v).hexdigest())
                                     for k, v in self.files.items()],
            ct_runtime_strata_binary=str(self.engine), ct_runtime_strata_port=port,
            ct_runtime_strata_service_dir=str(self.service_dir), ct_runtime_strata_log=str(self.log),
            ct_runtime_strata_home=str(self.root), ct_runtime_strata_model_mount=str(self.mount),
            ct_runtime_strata_model_dir=str(self.model), ct_runtime_strata_storage_reserve_gib=0,
            ct_runtime_strata_mirror_url=f"http://127.0.0.1:{port}/", ct_runtime_strata_readiness_retries=1,
        )

    def play(self, success=True, *, timeout=180):
        playbook = self.root / "play.yml"
        playbook.write_text("- hosts: localhost\n  gather_facts: false\n  roles: [ktooi.pve_inference.ct_runtime_strata]\n")
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook), "-e", json.dumps(self.values)],
            text=True, capture_output=True, timeout=timeout,
            env=dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_HOME=str(self.root / "ansible"),
                     ANSIBLE_COLLECTIONS_PATH=str(self.root / "collections")))
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode == 0, success, output)
        return output

    def test_repair_and_reuse_mirror(self):
        self.model.mkdir()
        for name, content in self.files.items():
            (self.model / name).write_bytes(content)
        (self.model / "tekken.json").unlink()
        (self.model / "params.json").write_bytes(b"x" * len(self.files["params.json"]))
        self.assertIn("restart requested", self.play())
        self.assertCountEqual(self.gets, ["/tekken.json", "/params.json"])
        self.assertEqual(self.posts[0][0], "/v1/chat/completions")
        self.assertEqual(self.posts[0][1]["model"], "nemochonk-nano")
        unit = self.unit.read_text()
        self.assertIn("--gpus 2 --gpu-ids 0,1", unit)
        self.assertIn("check_cuda.py --wait 120 5 0 1 --vmm", self.nano_dropin.read_text())
        self.assertIn(f"StandardError=append:{self.log}", unit)
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o640)
        self.log.write_text("diagnostic")
        self.assertIn("StartLimitBurst=3", unit)
        self.assertIn("RestartSec=15", unit)
        self.assertIn("nemochonk nemochonk-nano native", (self.root / "strata-nemochonk-watchdog.service").read_text())
        self.assertIn("--ctx 524288 --kv q8_0 --elastic 1 --kv-init 524288", unit)
        self.assertIn("ConditionPathIsMountPoint=" + str(self.mount), unit)
        self.gets.clear()
        self.values["ct_runtime_strata_mirror_url"] = ""
        output = self.play()
        self.assertIn("changed=0", output)
        self.assertNotIn("restart requested", output)
        self.assertEqual(self.log.read_text(), "diagnostic")
        self.assertFalse(self.gets)

    def test_read_only_nfs_snapshot(self):
        nfs = self.root / "collections/ansible_collections/ktooi/pve_inference/roles/model_nfs"
        shutil.copytree(ROOT / "roles/model_nfs", nfs)
        probe = nfs / "files/check_mount.py"
        probe.write_text("import sys\nassert sys.argv[2:] == ['nas:/export', 'ro', 'after', '4.1']\n")
        self.values["ct_model_nfs"] = dict(path=str(self.mount), src="nas:/export")
        self.values["ct_runtime_strata_mirror_url"] = ""
        self.values["ct_runtime_strata_model_mount"] = str(self.root / "other")
        self.assertIn("Use ct_model_nfs.path", self.play(False))
        del self.values["ct_runtime_strata_model_mount"]
        self.model.mkdir()
        for name, content in self.files.items():
            (self.model / name).write_bytes(content)
        self.assertIn("restart requested", self.play())
        self.assertIn(f"-M {self.mount} -S nas:/export -t nfs,nfs4 -O ro", self.unit.read_text())
        self.assertIn("changed=0", self.play())
        self.assertFalse(self.gets)

    def test_qwen4_validation(self):
        self.values.update(ct_runtime_strata_model_family="qwen4", ct_runtime_strata_model_format="safetensors")
        self.assertIn("qwen4 requires gguf", self.play(False))
        self.values["ct_runtime_strata_model_format"] = "gguf"
        self.assertIn("Use int8 or fp16", self.play(False))  # Nano's q8_0
        self.values.update(ct_runtime_strata_kv="int8", ct_runtime_strata_qwen4_conversation_cache_min_tokens=-1)
        self.assertIn("qwen4_conversation_cache_min_tokens", self.play(False))
        self.values.pop("ct_runtime_strata_qwen4_conversation_cache_min_tokens")
        self.values.update(ct_runtime_strata_kv="int8", ct_runtime_strata_download_models=False)
        self.values.pop("ct_runtime_strata_files")
        output = self.play(False)
        self.assertIn("Enable ct_runtime_strata_download_models", output)
        for shard in PINS["ct_runtime_strata_qwen4_files"]:
            self.assertIn(shard["name"], output)
        self.assertFalse(self.gets)
        self.assertFalse(self.unit.exists())

    def setup_python_server(self):
        # Local Git fixture for the Python server and Qwen4 tools.
        upstream = self.root / "upstream"
        terminal = upstream / "terminal"
        for folder in ("strata_control", "serve", "tools"):
            (terminal / folder).mkdir(parents=True)
        (terminal / "requirements.txt").write_text("--no-index\n")
        (terminal / "serve/server.py").write_text("import sys\nassert sys.argv[1:] == ['--help']\n")
        (terminal / "strata_control/qwen4_family.py").write_text(
            "def ensure_gguf_profile(path, backend):\n    path.write_text(backend)\n")
        (terminal / "tools/gguf_reader.py").write_text("""
from types import SimpleNamespace
class GGUFFile:
    def __init__(self, path):
        self.metadata = {"general.architecture": "qwen4exp", "split.count": 2 if "-of-00002." in path.name else 1,
                         "experts": 512 if "wrong-shape" in path.name else 256}
        self.tensors = [SimpleNamespace(name=name) for name in path.read_text().splitlines()]
""")
        (terminal / "tools/qwen4_intake.py").write_text("""
from types import SimpleNamespace
def geometry_qwen4(meta, arch, ntokens):
    return SimpleNamespace(n_expert=meta["experts"]), []
def match_known_shape(shape):
    return "q4_lite"
""")
        (terminal / "tools/qwen4_direct.py").write_text("""
from pathlib import Path
import argparse
parser = argparse.ArgumentParser()
parser.add_argument('--gguf')
parser.add_argument('--out')
args = parser.parse_args()
out = Path(args.out) / 'pack'
(out / 'tokenizer').mkdir(parents=True, exist_ok=True)
for f in ('native_experts.txt', 'index.txt', 'dense.bin', 'tokenizer/merges.txt',
          'tokenizer/vocab.json', 'tokenizer/token_type.json', 'tokenizer/tokenizer.json'):
    (out / f).write_text(args.gguf)
""")
        for cmd in [["init", "-q"], ["add", "."], ["commit", "-qm", "fixture"], ["tag", "test"]]:
            subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=test@example.org", *cmd],
                           cwd=upstream, check=True)
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=upstream, text=True).strip()
        build = self.role / "tasks/build.yml"
        build.write_text(build.read_text().replace("https://github.com/Niko1221/Strata.git", upstream.as_uri()))
        self.values.update(ct_runtime_strata_tag="test", ct_runtime_strata_revision=revision)

    def setup_qwen4(self):
        self.setup_python_server()
        (self.supervision / "files/check_cuda.py").write_text(
            "import os, sys\nassert sys.argv[1:] == ['0','1','2','3','--vmm']\nassert os.getenv('CUDA_DEVICE_ORDER') == 'PCI_BUS_ID'\n")
        self.engine.write_text(f"""#!/bin/sh
case "$1" in
  --version) echo 'strata {PINS["ct_runtime_strata_engine_version"]}' ;;
  --geometry) echo q4_lite ;;
  *) exit 2 ;;
esac
""")
        self.health = dict(status="ok", service="strata", family="qwen4", model="qwen4", loaded=True, max_context=524288)
        self.files = {f["name"]: tensor for f, tensor in zip(PINS["ct_runtime_strata_qwen4_files"],
                      [b"blk.0.attn_qkv_gate.weight", b"per_layer_token_embd.weight"])}
        port = self.values["ct_runtime_strata_port"]
        self.values.update(yaml.safe_load((ROOT / "examples/strata/qwen4-35b-512k.yml").read_text()))
        self.values.update(
            ct_runtime_strata_port=port, ct_runtime_strata_model_dir=str(self.model),
            ct_runtime_strata_files=[dict(name=k, size=len(v), sha256=hashlib.sha256(v).hexdigest())
                                     for k, v in self.files.items()],
            ct_runtime_strata_download_models=True, ct_runtime_strata_readiness_delay=1)

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_qwen4_gguf(self):
        self.setup_qwen4()
        self.values["ct_runtime_strata_qwen4_conversation_cache_min_tokens"] = 0
        self.key = "example-test-token"
        self.values["ct_runtime_strata_api_key"] = self.key
        self.health["api_key"] = True
        # The first play also clones the local tag and bootstraps pip in a fresh venv.
        self.assertIn("restart requested", self.play(timeout=180))
        self.assertCountEqual(self.gets, ["/" + k for k in self.files])
        self.assertEqual(self.posts[0][1]["reasoning_effort"], "off")
        config = self.root / "strata-qwen4.service.json"
        params = json.loads(config.read_text())
        self.assertNotIn(self.key, config.read_text() + self.unit.read_text())
        self.assertIn(("/v1/models", None), self.auth)
        self.assertIn(("/v1/models", "Bearer " + self.key), self.auth)
        self.assertIn(("/v1/chat/completions", "Bearer " + self.key), self.auth)
        self.assertEqual(params["gpu"], [0, 1, 2, 3])
        self.assertEqual(params["log"], str(self.log))
        dropin = self.root / "strata-qwen4.service.d/50-pve-inference.conf"
        self.assertIn("check_cuda.py --wait 120 5 0 1 2 3 --vmm", dropin.read_text())
        self.assertEqual(params["arch"], "qwen4exp_q4_lite")
        self.assertEqual(params["layer_split"], "auto")
        args = dict(zip(params["args"][::2], params["args"][1::2]))
        self.assertEqual(args["--max-context"], "524288")
        self.assertEqual(args["--kv-resident"], "32768")
        self.assertEqual(args["--conversation-cache-min-tokens"], "0")
        self.assertEqual(args["--kv"], "int8")
        first, second = (self.model / k for k in self.files)
        self.assertEqual(args["--native"], str(first))
        self.assertEqual(args["--ple-gguf"], str(second))
        self.assertIn(f"--engine strata --config {config} --offline", self.unit.read_text())
        self.assertNotIn("--gpu-ids", self.unit.read_text())
        self.gets.clear()
        self.values["ct_runtime_strata_download_models"] = False
        self.values["ct_runtime_strata_verify_model_hash"] = False
        self.assertIn("changed=0", self.play())
        (Path(params["tokenizer"]) / "vocab.json").unlink()
        self.assertIn("restart requested", self.play())
        second.write_bytes(b"x" * second.stat().st_size)
        self.assertIn("lacks the Qwen4 PLE table", self.play(False))
        self.assertFalse(self.gets)

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_custom_qwen4_from_host_vars(self):
        self.setup_qwen4()
        self.model.mkdir()
        content = b"\n".join(self.files.values())
        (self.model / "variant.gguf").write_bytes(content)
        (self.model / "wrong-shape.gguf").write_bytes(content)
        self.health["model"] = "variant"
        host_vars = self.root / "host_vars/localhost.yml"
        host_vars.parent.mkdir()
        settings = dict(ct_runtime_strata_model_family="qwen4", ct_runtime_strata_model_profile="custom",
                        ct_runtime_strata_model_files=[dict(name="variant.gguf")],
                        ct_runtime_strata_model_dir=str(self.model), ct_runtime_strata_served_model_name="variant",
                        ct_runtime_strata_download_models=False, ct_runtime_strata_verify_model_hash=False)
        for key in [*settings, "ct_runtime_strata_files"]:
            self.values.pop(key, None)
        host_vars.write_text(yaml.safe_dump(settings))
        self.assertIn("restart requested", self.play(timeout=180))
        config = self.root / "strata-qwen4.service.json"
        first = json.loads(config.read_text())
        args = dict(zip(first["args"][::2], first["args"][1::2]))
        self.assertEqual(args["--native"], str(self.model / "variant.gguf"))
        self.assertNotIn("--conversation-cache-min-tokens", args)
        self.assertEqual(args["--ple-gguf"], args["--native"])
        self.assertEqual(first["model_name"], "variant")
        self.assertIn("changed=0", self.play())
        settings["ct_runtime_strata_model_files"] = [dict(name="wrong-shape.gguf")]
        host_vars.write_text(yaml.safe_dump(settings))
        self.assertIn("does not match Qwen4", self.play(False))
        self.assertEqual(first, json.loads(config.read_text()))
        self.assertFalse(self.gets)

        self.files = {f"other-{i:05d}-of-00002.gguf": b for i, b in enumerate(self.files.values(), 1)}
        settings.update(ct_runtime_strata_download_models=True, ct_runtime_strata_verify_model_hash=True,
                        ct_runtime_strata_model_files=[dict(name=k, size=len(v), sha256=hashlib.sha256(v).hexdigest())
                                                       for k, v in self.files.items()])
        host_vars.write_text(yaml.safe_dump(settings))
        self.assertIn("restart requested", self.play())
        self.assertCountEqual(self.gets, ["/" + k for k in self.files])
        second = json.loads(config.read_text())
        self.assertNotEqual(first["tokenizer"], second["tokenizer"])
        args = dict(zip(second["args"][::2], second["args"][1::2]))
        self.assertEqual(args["--ple-gguf"], str(self.model / "other-00002-of-00002.gguf"))

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_authenticated_nano_and_cleanup(self):
        self.setup_python_server()
        native = self.health
        self.health = dict(status="ok", service="strata", family="nemochonk", model=native["model"],
                           loaded=True, max_context=524288, api_key=True)
        self.key = "test-only-token=="
        self.values.update(ct_runtime_strata_api_key=self.key, ct_runtime_strata_gpu_wait_timeout=0,
                           ct_runtime_strata_restart="always", ct_runtime_strata_start_limit_burst=5)
        output = self.play()
        unit = self.unit.read_text()
        config = (self.root / "strata-nemochonk.service.json").read_text()
        self.assertNotIn(self.key, output + unit + config)
        self.assertIn("serve/server.py", unit)
        self.assertIn("Restart=always", unit)
        self.assertIn("StartLimitBurst=5", unit)
        self.assertIn("--wait 0 5 0 1", self.nano_dropin.read_text())
        secret = self.service_dir / "api.env"
        self.assertIn(f"EnvironmentFile={secret}", unit)
        self.assertEqual(secret.read_text(), f"STRATA_API_KEY={self.key}\n")
        self.assertEqual(secret.stat().st_mode & 0o777, 0o600)
        args = json.loads(config)["args"]
        self.assertEqual(args[args.index("--gpu-ids") + 1], "0,1")
        self.assertIn(("/v1/models", None), self.auth)
        self.assertIn(("/v1/chat/completions", "Bearer " + self.key), self.auth)
        timer = self.root / "strata-nemochonk-watchdog.timer"
        rotation = self.root / "strata-engine-strata-nemochonk"
        self.assertIn("OnUnitInactiveSec=30s", timer.read_text())
        self.assertIn("copytruncate", rotation.read_text())

        self.health, self.key = native, ""
        self.values.update(ct_runtime_strata_api_key="", ct_runtime_strata_watchdog_enabled=False,
                           ct_runtime_strata_engine_log_enabled=False)
        self.assertIn("restart requested", self.play())
        for file in (secret, timer, timer.with_suffix(".service"), self.service_dir / "watchdog.py", rotation):
            self.assertFalse(file.exists(), file)
        unit = self.unit.read_text()
        self.assertNotIn("StandardError=append:", unit)
        self.assertNotIn("EnvironmentFile=", unit)
        self.assertIn("--served-model-name", unit)
        self.assertIn("changed=0", self.play())

    def test_invalid_policy_fails_before_download(self):
        for key in ("none", "token\nHANDOFF=x"):
            self.values["ct_runtime_strata_api_key"] = key
            output = self.play(False)
            self.assertIn("Require a single", output)
            self.assertNotIn("HANDOFF", output)
        self.values.update(ct_runtime_strata_api_key="", ct_runtime_strata_watchdog_failure_threshold=0)
        self.assertIn("Validate runtime supervision options", self.play(False))
        self.assertFalse(self.gets)

    def test_elastic_kv_growth(self):
        for initial in [255, 524289, "4096"]:
            self.values["ct_runtime_strata_kv_init"] = initial
            self.assertIn("kv_init between", self.play(False))
        self.assertFalse(self.gets)
        self.values["ct_runtime_strata_kv_init"] = 4096
        self.assertIn("restart requested", self.play())
        self.assertIn("--ctx 524288 --kv q8_0 --elastic 1 --kv-init 4096 ", self.unit.read_text())

    def test_fail_before_download(self):
        self.values["ct_runtime_strata_gpu_ids"] = [0, 0]
        self.assertIn("distinct CUDA indices", self.play(False))
        self.values["ct_runtime_strata_gpu_ids"] = [0, 1]
        self.engine.write_text("#!/bin/sh\necho 'ncx runtime'\n")
        self.assertIn("Pack-only ncx", self.play(False))
        self.assertFalse(self.gets)
        self.assertFalse(self.unit.exists())

    @unittest.skipUnless(shutil.which("cmake") and shutil.which("ninja") and shutil.which("git"),
                         "requires Git, CMake and Ninja")
    def test_upgrade_native_target_from_checked_tag(self):
        upstream = self.root / "upstream"
        source = upstream / "engine/src/nemochonk"
        source.mkdir(parents=True)
        shutil.copy(self.engine, source / "stub")
        (source / "CMakeLists.txt").write_text("""cmake_minimum_required(VERSION 3.18)
project(nano NONE)
if(NOT CMAKE_CUDA_ARCHITECTURES STREQUAL "86")
  message(FATAL_ERROR "Expected Ampere")
endif()
add_custom_target(strata-nemochonk
  COMMAND ${CMAKE_COMMAND} -E copy ${CMAKE_CURRENT_SOURCE_DIR}/stub ${CMAKE_BINARY_DIR}/strata-nemochonk)
""")

        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=fixture", "-c", "user.email=test@example.org",
                                            *args], cwd=upstream, text=True).strip()

        def release(tag, version):
            stub = self.engine.read_text().replace(
                'case "$1" in', f'case "$1" in\n  --version) echo "strata-nemochonk {version}" ;;')
            (source / "stub").write_text(stub)
            git("add", ".")
            git("commit", "-qm", tag)
            git("tag", "-a", tag, "-m", tag)
            return git("rev-parse", "HEAD")

        git("init", "-q")
        previous = release("v0.2.37", "0.1.89")
        current = release(PINS["ct_runtime_strata_tag"], PINS["ct_runtime_strata_engine_version"])
        build = self.root / "collections/ansible_collections/ktooi/pve_inference/roles/ct_runtime_strata/tasks/build.yml"
        build.write_text(build.read_text().replace("https://github.com/Niko1221/Strata.git", upstream.as_uri()))
        (self.root / "bin").mkdir()
        (self.root / "bin/nvcc").symlink_to(self.engine)
        self.values.update(ct_runtime_strata_binary="", ct_runtime_strata_cuda_home=str(self.root),
                           ct_runtime_strata_revision=previous, ct_runtime_strata_tag="v0.2.37",
                           ct_runtime_strata_source_dir=str(self.root / "source"),
                           ct_runtime_strata_engine_version="0.1.89")
        self.assertIn("restart requested", self.play())
        self.assertEqual(len(self.gets), 7)
        old_unit = self.unit.read_text()
        self.assertIn("ExecStart=" + str(self.root / f"build-{previous}-"), old_unit)
        self.gets.clear()

        # Keep the previous release intact even if the new tag points at an unexpected commit.
        del self.values["ct_runtime_strata_source_dir"]
        del self.values["ct_runtime_strata_tag"], self.values["ct_runtime_strata_engine_version"]
        self.values["ct_runtime_strata_revision"] = "0" * 40
        self.assertIn("Expected " + "0" * 40, self.play(False))
        self.assertEqual(self.unit.read_text(), old_unit)
        self.values["ct_runtime_strata_revision"] = current
        self.assertIn("restart requested", self.play())
        self.assertIn("ExecStart=" + str(self.root / f"build-{current}-"), self.unit.read_text())
        self.assertEqual((self.root / "source/.git/HEAD").read_text().strip(), previous)
        self.assertIn("changed=0", self.play())
        self.assertFalse(self.gets)

        # A stale executable in a managed build directory must fail before a repair download.
        (self.model / "params.json").unlink()
        self.values["ct_runtime_strata_engine_version"] = "0.1.89"
        self.assertIn("Expected strata-nemochonk 0.1.89", self.play(False))
        self.assertFalse(self.gets)

        # Rebuilding for another GPU architecture must not compile a modified checkout.
        del self.values["ct_runtime_strata_engine_version"]
        self.values["ct_runtime_strata_cuda_arch"] = "89"
        (self.root / f"source-{current}" / "engine/src/nemochonk/stub").write_text("changed")
        self.assertIn("Reject local source changes", self.play(False))
        self.assertFalse(self.gets)
