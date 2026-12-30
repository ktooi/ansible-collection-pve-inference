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


def bundle(revision=None):
    files = {
        "bin/llama-server": b"""#!/bin/sh
[ "$CUDA_DEVICE_ORDER" = PCI_BUS_ID ] || exit 2
[ "$1" = --list-devices ] && { [ "$CUDA_VISIBLE_DEVICES" = 2 ] || [ "$CUDA_VISIBLE_DEVICES" = 3 ]; } || exit 2
echo '  CUDA0: fixture (24000 MiB, 23900 MiB free)'
""",
        "chonk_launch.py": b"""import sys
assert '--dry-run' in sys.argv and '--json' in sys.argv
assert sys.argv[sys.argv.index('--ctx') + 1] == '524288'
""",
    }
    prefix = BUNDLE
    if revision is not None:
        prefix = "chonk-" + revision + "-linux-x64-cuda"
        files["REVISION"] = (revision + "\n").encode()
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{prefix}/{name}")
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
        self.chat_requests = []
        self.context = 524288
        self.alias = "nemochonk-nano"
        self.filename = "model.gguf"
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
                elif self.path == "/chonk_stats":
                    self.reply(dict(shared_experts=getattr(fixture, "shared_stats", dict(
                        mode="pageable", workers=2, expert_bytes=10, registered_bytes=0,
                        groups=2, groups_in_graph=0))))
                elif self.path == "/props":
                    self.reply(dict(total_slots=1, model_path=str(fixture.model / fixture.filename),
                                    default_generation_settings=dict(n_ctx=fixture.context)))
                elif self.path == "/v1/models":
                    self.reply({"data": [{"id": fixture.alias}]})
                else:
                    self.send_error(404)

            def do_POST(self):
                fixture.calls.append(self.path)
                if not self.authorized():
                    return self.send_error(401)
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path != "/v1/chat/completions" or data["model"] != fixture.alias:
                    return self.send_error(400)
                fixture.chat_requests.append(data)
                self.reply({"choices": [{"message": {"content": "OK"}}]})

        self.handler = Handler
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
        supervision = collection / "roles/ct_runtime_supervision"
        shutil.copytree(ROOT / "roles/ct_runtime_supervision", supervision)
        router = collection / "roles/ct_runtime_load_balancer"
        shutil.copytree(ROOT / "roles/ct_runtime_load_balancer", router)
        # Both roles share a parent. Ansible gives missing ancestors the leaf's permissions.
        self.shared = self.root / "pve-inference"
        for role_dir in (router, supervision):
            variables = role_dir / "vars/main.yml"
            variables.write_text(variables.read_text().replace("/etc/pve-inference", str(self.shared)))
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
        (self.root / "meminfo").write_text("MemTotal: 8388608 kB\n")
        probe.write_text(probe.read_text()
                         .replace("    check_cpu()", "")
                         .replace("/sys/fs/cgroup/memory.max", str(self.root / "memory.max"))
                         .replace("/proc/meminfo", str(self.root / "meminfo"))
                         .replace("    verify_storage(mount, directory, nfs_src, read_only)", "    assert mount.is_dir()")
                         .replace("    verify_storage(mount, directory, nfs_src, False)", "    assert mount.is_dir()"))
        # Exercise service lifecycle decisions without talking to the host systemd.
        def stub_systemd(steps):
            for step in steps:
                if "block" in step:
                    stub_systemd(step["block"])
                if "ansible.builtin.systemd_service" in step:
                    unit = step.pop("ansible.builtin.systemd_service")
                    step["ansible.builtin.debug"] = {"msg": unit.get("state", "reload") + " " + unit.get("name", "")}

        for path in [*role.glob("tasks/*.yml"), *supervision.glob("tasks/*.yml"), *router.glob("tasks/*.yml")]:
            content = path.read_text().replace("/etc/systemd/system", str(self.root)).replace("/run/", str(self.root) + "/")
            if "ansible.builtin.systemd_service:" in content or path == router / "tasks/install.yml":
                steps = yaml.safe_load(content)
                if path == router / "tasks/install.yml":
                    steps = [step for step in steps if not any(module in step for module in (
                        "ansible.builtin.apt", "ansible.builtin.user", "ansible.builtin.group"))]
                stub_systemd(steps)
                content = yaml.safe_dump(steps)
            path.write_text(content)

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
        self.assertIn("restarted chonkcpp.service", self.play())
        self.assertNotIn("/model.gguf", self.calls)
        self.assertIn("/mtp.gguf", self.calls)
        self.assertIn("/v1/chat/completions", self.calls)
        self.assertNotIn("reasoning_effort", self.chat_requests[0])
        self.assertEqual(self.chat_requests[0]["chat_template_kwargs"], {"reasoning_effort": "low"})
        self.assertEqual(self.chat_requests[0]["max_tokens"], 512)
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
        self.assertNotIn("restarted chonkcpp.service", log)
        self.assertFalse(set(self.web).intersection(self.calls))

    def second_endpoint(self):
        other = ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        return other.server_port

    def test_replicas_share_weights_and_retire_independently(self):
        port = self.second_endpoint()
        workers = [
            dict(name="a", model_ref="nemochonk-nano", gpu_index=2),
            dict(name="b", model_ref="nemochonk-nano", gpu_index=3, port=port),
        ]
        self.values.update(ct_runtime_chonkcpp_instances=workers,
                           ct_runtime_chonkcpp_models={"nemochonk-nano": {"model": self.values["ct_runtime_chonkcpp_model"]}},
                           ct_runtime_supervision={"gpu_check_enabled": True, "watchdog_enabled": True})
        self.unit.write_text('# GGUF SHA-256 ["previous"]\n')
        self.assertIn("stopped chonkcpp.service", self.play())
        self.assertFalse(self.unit.exists())
        self.assertEqual(self.calls.count("/model.gguf"), 1)
        self.assertEqual(self.calls.count("/v1/chat/completions"), 2)
        for worker in workers:
            name = "chonkcpp@" + worker["name"]
            unit = (self.root / (name + ".service")).read_text()
            self.assertIn("--gpu-index " + str(worker["gpu_index"]), unit)
            self.assertIn("model-storage-" + worker["name"] + ".json", unit)
            timer = (self.root / (name + "-watchdog.service")).read_text()
            self.assertIn(name + ".service 127.0.0.1 " + str(worker.get("port", self.values["ct_runtime_chonkcpp_port"])), timer)
            dropin = (self.root / (name + ".service.d/50-pve-inference.conf")).read_text()
            self.assertIn("--wait 120 5 " + str(worker["gpu_index"]), dropin)
        workers[1]["enabled"] = False
        (self.root / "chonkcpp@other.service").write_text("# unrelated")
        log = self.play()
        self.assertIn("stopped chonkcpp@b.service", log)
        self.assertNotIn("stopped chonkcpp@a.service", log)
        self.assertFalse((self.root / "chonkcpp@b.service").exists())
        self.assertFalse((self.root / "opt/model-storage-b.json").exists())
        self.assertFalse((self.root / "chonkcpp@b-watchdog.timer").exists())
        self.assertFalse((self.root / "chonkcpp@b.service.d/50-pve-inference.conf").exists())
        self.assertTrue((self.root / "chonkcpp@other.service").exists())
        self.assertEqual(self.calls.count("/model.gguf"), 1)

    def test_qwen_host_table_and_router_lifecycle(self):
        self.alias = "qwen4"
        self.filename = "Qwen4-00001-of-00002.gguf"
        table = "engram.gguf_file"
        (self.model / self.filename).write_bytes(b"main")
        (self.model / table).write_bytes(b"tables")
        port = self.values["ct_runtime_chonkcpp_port"]
        self.values.update(
            ct_runtime_chonkcpp_mirror_url="",
            ct_runtime_chonkcpp_models={"pack": dict(model_family="qwen4-moe", model=artifact(self.filename, b"main"),
                                                     host_table=artifact(table, b"tables"))},
            ct_runtime_chonkcpp_instances=[dict(name="east", model_ref="pack", served_model_name=self.alias)],
            ct_runtime_chonkcpp_load_balancer=dict(enabled=True, port=self.second_endpoint()),
        )
        self.play()
        unit = (self.root / "chonkcpp@east.service").read_text()
        self.assertNotIn("chat_template_kwargs", self.chat_requests[0])
        self.assertEqual(self.chat_requests[0]["max_tokens"], 128)
        self.assertIn("--model-family qwen4-moe", unit)
        self.assertIn("LLAMA_ARG_SHARD=" + str(self.model / table), unit)
        self.assertIn("CHONK_QWEN4_HOST_PLE=1", unit)
        config = self.shared / "lb-chonkcpp/config.json"
        self.assertEqual(self.shared.stat().st_mode & 0o777, 0o711)
        self.assertEqual(config.parent.stat().st_mode & 0o777, 0o750)
        data = json.loads(config.read_text())
        self.assertEqual(data["api_key"], self.values["ct_runtime_chonkcpp_api_key"])
        self.assertEqual(config.stat().st_mode & 0o777, 0o640)
        self.assertEqual(data["backends"], [dict(name="east", model=self.alias, port=port, host="127.0.0.1")])
        service = self.root / "pve-inference-lb-chonkcpp.service"
        self.assertNotIn("fixture-private-key", service.read_text())
        # Reproduce a router-first deployment from before the shared parent fix.
        self.shared.chmod(0o750)
        self.values["ct_runtime_supervision"] = {"gpu_check_enabled": True}
        self.play()
        probe = self.shared / "chonkcpp@east/check_cuda.py"
        self.assertEqual(self.shared.stat().st_mode & 0o777, 0o711)
        self.assertEqual(probe.parent.stat().st_mode & 0o777, 0o755)
        self.assertEqual(probe.stat().st_mode & 0o777, 0o644)
        self.assertEqual(config.parent.stat().st_mode & 0o777, 0o750)
        self.assertEqual(config.stat().st_mode & 0o777, 0o640)
        self.assertIn("changed=0", self.play())
        self.values["ct_runtime_chonkcpp_load_balancer"] = {"enabled": False}
        self.assertIn("stopped pve-inference-lb-chonkcpp.service", self.play())
        self.assertFalse(service.exists())
        self.assertFalse(config.exists())

    def fork_archive(self):
        revision = yaml.safe_load((ROLE / "vars/main.yml").read_text())["ct_runtime_chonkcpp_fork_revision"]
        data = bundle(revision)
        archive = self.root / "fork.tar.gz"
        archive.write_bytes(data)
        self.values.update(ct_runtime_chonkcpp_fork_archive=str(archive),
                           ct_runtime_chonkcpp_fork_sha256=hashlib.sha256(data).hexdigest(),
                           ct_runtime_chonkcpp_shared_experts="auto")
        return revision

    def test_fork_two_workers_one_device(self):
        rev = self.fork_archive()
        self.values.update(
            ct_runtime_chonkcpp_instances=[
                dict(name="a", model_ref="nemochonk-nano", vram_budget_mib=11500),
                dict(name="b", model_ref="nemochonk-nano", port=self.second_endpoint(), vram_budget_mib=10500),
            ],
            ct_runtime_chonkcpp_models={"nemochonk-nano": {"model": self.values["ct_runtime_chonkcpp_model"]}},
        )
        self.play()
        self.assertNotIn("/release.tar.gz", self.calls)
        self.assertEqual(self.calls.count("/chonk_stats"), 2)
        self.assertEqual(self.calls.count("/model.gguf"), 1)
        for name, budget in (("a", 11500), ("b", 10500)):
            unit = (self.root / ("chonkcpp@" + name + ".service")).read_text()
            self.assertIn("chonk-" + rev + "-linux-x64-cuda", unit)
            self.assertIn("--gpu-index 2", unit)
            self.assertIn("--force-cmoe --shared-experts auto --vram-budget-mib " + str(budget), unit)
        self.assertNotIn("restarted chonkcpp@", self.play())

    def test_fork_memfd(self):
        self.fork_archive()
        self.values["ct_runtime_chonkcpp_shared_experts"] = "memfd"
        self.shared_stats = dict(mode="memfd", workers=1, expert_bytes=10, registered_bytes=4096,
                                 groups=2, groups_in_graph=2, memfd_scheduler_bytes=0)
        self.play()
        self.assertIn("--shared-experts memfd", self.unit.read_text())
        self.shared_stats.pop("memfd_scheduler_bytes")
        self.assertIn("Check the pinned fork revision", self.play(False))
        self.shared_stats["memfd_scheduler_bytes"] = 8192
        self.shared_stats["groups_in_graph"] = 1
        self.assertIn("Check the pinned fork revision", self.play(False))

    def test_fork_safety(self):
        self.values["ct_runtime_chonkcpp_shared_experts"] = "auto"
        self.assertIn("require the fork archive", self.play(False))
        self.fork_archive()
        self.values["ct_runtime_chonkcpp_vram_budget_mib"] = 24500
        self.assertIn("Cannot fit declared worker budgets", self.play(False))
        self.values["ct_runtime_chonkcpp_fork_sha256"] = "a" * 64
        self.assertIn("failed SHA-256 verification", self.play(False))
        self.assertFalse(self.calls)
        self.assertFalse(self.unit.exists())

    def test_mixed_fork_topology(self):
        from ansible.errors import AnsibleFilterError

        planner = runpy.run_path(str(ROOT / "plugins/filter/chonkcpp.py"))["chonkcpp_plan"]
        mount = "/mnt/models"
        defaults = dict(fork=True, shared_experts="auto", gpu_index=0, port=8300,
                        bind_host="127.0.0.1", model_family="nemochonk", context=8192, parallel=1,
                        ubatch=512, cache_mib=0, vram_tier="24GB",
                        source=dict(model_dir=mount, mirror_url=""))
        placement = dict(a=[0, 1], b=[2, 3], c=[4], d=[5], e=[0, 2], f=[1, 3])
        models = {ref: dict(model=artifact(ref + ".gguf", ref.encode())) for ref in placement}
        instances = []
        for ref, devices in placement.items():
            for gpu in devices:
                instances.append(dict(name=f"{ref}-{gpu}", gpu_index=gpu, model_ref=ref,
                                      port=8331 + len(instances), vram_budget_mib=11000))
        instances.append(dict(name="spare", enabled=False))

        def plan(verify=True):
            return planner(instances, models, defaults, mount, False, verify)

        result = plan()
        self.assertEqual(len(result["sources"]), 6)
        self.assertEqual([w["shared_ordinal"] for w in result["workers"]], [1, 2, 1, 2, 1, 1, 1, 2, 1, 2])
        for worker in result["workers"]:
            self.assertEqual(worker["device_budget_mib"], 11000 if worker["gpu_index"] in (4, 5) else 22000)
        with self.assertRaisesRegex(AnsibleFilterError, "model hash"):
            plan(False)
        for overrides, error in [({"vram_budget_mib": 14000}, "exceed declared"),
                                 ({"vram_budget_mib": 0}, "positive vram_budget"),
                                 ({"vram_tier": "12GB"}, "conflicting VRAM"),
                                 ({"cache_mib": 256}, "cache_mib=0")]:
            with self.subTest(overrides=overrides), patch.dict(instances[0], overrides):
                with self.assertRaisesRegex(AnsibleFilterError, error):
                    plan()

    def test_shared_ram_keeps_drafts_and_unshared_workers_private(self):
        a, b, part, draft = [dict(name=name, size=1) for name in ("a", "b", "part", "draft")]
        sources = {"one": dict(files=[a, part, draft], draft=draft), "two": dict(files=[b])}
        files, overhead = PROBE["ram_plan"](sources, ["one", "two", "one", "one", "two"],
                                            ["pinned", "auto", "off", "auto", "pageable"], 3)
        self.assertEqual(files, [a, part, draft, b, a, part, draft, draft])
        self.assertEqual(overhead, 13)
        files, overhead = PROBE["ram_plan"](sources, ["two"] * 3, ["memfd", "pageable", "memfd"], 3)
        self.assertEqual(files, [b, b])
        self.assertEqual(overhead, 9)

    def test_conflicting_workers_are_rejected_before_download(self):
        workers = [dict(name="a", model_ref="nano"), dict(name="b", model_ref="nano", port=8132)]
        self.values.update(ct_runtime_chonkcpp_instances=workers,
                           ct_runtime_chonkcpp_models={"nano": {"model": self.values["ct_runtime_chonkcpp_model"]}})
        self.assertIn("duplicate gpu_index", self.play(False))
        workers[1].update(gpu_index=3, port=self.values["ct_runtime_chonkcpp_port"])
        self.assertIn("duplicate port", self.play(False))
        workers[1].update(port=8132, context=4096)
        self.assertIn("replicas must share", self.play(False))
        workers[1].update(context=524288)
        self.values["ct_runtime_chonkcpp_load_balancer"] = dict(enabled=True, port=8132)
        self.assertIn("exclude the frontend port", self.play(False))
        self.assertFalse(self.calls)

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
        limit.write_text(str(2 * 1024**3))
        PROBE["check_limits"](files, limit)
        with self.assertRaisesRegex(SystemExit, "CT memory.max"):
            PROBE["check_limits"](files * 2, limit, workers=2)
        limit.write_text("1073741824")
        with self.assertRaisesRegex(SystemExit, "CT memory.max"):
            PROBE["check_limits"](files, limit)

    def test_replica_ram_uses_guest_total_even_with_unlimited_cgroup(self):
        files = [dict(size=3 * 1024**3)] * 2
        limit = self.root / "memory.max"
        info = self.root / "meminfo"
        info.write_text("MemTotal:       4194304 kB\n")
        for value in (None, "max", str(16 * 1024**3)):
            if value is not None:
                limit.write_text(value)
            with self.assertRaisesRegex(SystemExit, r"MemTotal .*8\.00 GiB for 2"):
                PROBE["check_limits"](files, limit, workers=2, meminfo=info)
        info.write_text("MemTotal: 8388608 kB\nMemAvailable: 1 kB\n")
        PROBE["check_limits"](files, limit, workers=2, meminfo=info)
        limit.write_text(str(4 * 1024**3))
        with self.assertRaisesRegex(SystemExit, "CT memory.max"):
            PROBE["check_limits"](files, limit, workers=2, meminfo=info)

    def test_storage_guards(self):
        f = self.values["ct_runtime_chonkcpp_model"]
        with self.assertRaisesRegex(SystemExit, "separate model filesystem"):
            PROBE["plan"](self.root, self.model, [f], 0)
        with patch.dict(PROBE["plan"].__globals__, verify_storage=lambda *_: None):
            with self.assertRaisesRegex(SystemExit, "including reserve"):
                PROBE["plan"](self.root, self.model, [f], 10**9)
            with self.assertRaisesRegex(SystemExit, "including reserve"):
                PROBE["plan"](self.root, self.model, [f], 0, reserved=10**18)
            (self.model / f["name"]).symlink_to(self.root / "missing")
            with self.assertRaisesRegex(SystemExit, "non-regular"):
                PROBE["plan"](self.root, self.model, [f], 0)
