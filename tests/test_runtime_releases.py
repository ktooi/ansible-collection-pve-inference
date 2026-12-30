"""Run release-specific Ansible tasks offline, without GPUs or systemd."""

import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class RuntimeReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        collection = self.root / "collections/ansible_collections/ktooi/pve_inference"
        collection.parent.mkdir(parents=True)
        collection.symlink_to(ROOT)

    def render(self, name, success=True, install=False, **overrides):
        role = ROOT / "roles" / f"ct_runtime_{name}"
        steps = yaml.safe_load((role / "tasks/main.yml").read_text())
        tasks = [step for step in steps if "ansible.builtin.assert" in step and "when" not in step]
        if name == "tgi":
            tasks.extend(step for step in steps if "native TGI" in step["name"] or "preinstalled TGI" in step["name"])
        if install:
            modules = {"ansible.builtin.stat", "ansible.builtin.get_url", "ansible.builtin.unarchive"}
            tasks.extend(step for step in steps if modules.intersection(step) or "archive parents" in step["name"])
        for suffix in ("env", "service"):
            tasks.append({"ansible.builtin.template": {
                "src": str(role / "templates" / f"{name}.{suffix}.j2"),
                "dest": str(self.root / suffix),
            }})
        values = {**yaml.safe_load((role / "defaults/main.yml").read_text()), **overrides}
        values.update(ansible_python_interpreter=sys.executable, ansible_facts={"architecture": "x86_64"})
        handler = {"name": "Restart ollama", "ansible.builtin.debug": {"msg": "restart requested"}}
        play = self.root / "play.yml"
        play.write_text(yaml.safe_dump([dict(hosts="localhost", gather_facts=False, vars=values,
                                              tasks=tasks, handlers=[handler])]))
        result = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local", str(play)],
            env=dict(os.environ, ANSIBLE_COLLECTIONS_PATH=str(self.root / "collections")),
            text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result.stdout

    def test_sglang_parser_and_verification_budget(self):
        self.render("sglang", ct_runtime_sglang_enable_mtp=True,
                    ct_runtime_sglang_tokenizer_path="/models/tokenizer",
                    ct_runtime_launcher_tool_call_parser="qwen4", ct_runtime_launcher_reasoning_parser="qwen4")
        unit = (self.root / "service").read_text()
        self.assertIn("/bin/sglang serve", unit)
        self.assertIn("--reasoning-parser qwen4 --speculative-algorithm EAGLE", unit)
        self.assertIn("--tokenizer-path /models/tokenizer --tool-call-parser qwen4 --reasoning-parser qwen4", unit)
        self.assertIn("--speculative-num-steps 2 --speculative-eagle-topk 1", unit)
        self.render("sglang", ct_runtime_sglang_version="")
        self.assertIn("/bin/python -m sglang.launch_server", (self.root / "service").read_text())
        self.assertIn("verification tokens", self.render("sglang", False, ct_runtime_sglang_enable_mtp=True,
                                                        ct_runtime_sglang_mtp_num_draft_tokens=1))

    def test_tgi_checks_native_launcher_and_leaves_output_space(self):
        launcher = self.root / "text-generation-launcher"
        launcher.write_text('#!/bin/sh\ntest "$1" = --version && echo "text-generation-launcher 3.3.6-dev0"\n')
        launcher.chmod(0o755)
        values = dict(ct_runtime_tgi_launcher_cmd=str(launcher))
        self.render("tgi", ct_runtime_tgi_version="3.3.6-dev0", **values)
        unit = (self.root / "service").read_text()
        self.assertNotIn("--dtype", unit)
        self.assertIn("--max-input-tokens", unit)
        self.assertIn("TGI_MAX_INPUT_LENGTH=7168\nTGI_MAX_TOTAL_TOKENS=8192", (self.root / "env").read_text())
        self.assertIn("Provision the native", self.render("tgi", False, ct_runtime_tgi_version="3.3.6", **values))
        self.assertIn("reserve output space", self.render("tgi", False, ct_runtime_tgi_max_input_length=8192, **values))

    def test_ollama_archive_permissions_checksum_and_read_only_store(self):
        archive = self.root / "source.tar.gz"
        with tarfile.open(archive, "w:gz") as out:
            entry = tarfile.TarInfo("bin/ollama")
            entry.size, entry.mode = 4, 0o755
            out.addfile(entry, io.BytesIO(b"test"))
        prefix = self.root / "prefix"
        prefix.mkdir(mode=0o750)
        values = dict(ct_runtime_ollama_binary_dest_dir=str(prefix), ct_runtime_ollama_binary_url=archive.as_uri(),
                      ct_runtime_ollama_binary_archive=str(self.root / "cache.tar.gz"),
                      ct_runtime_ollama_binary_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
                      ct_runtime_ollama_flash_attention=True, ct_runtime_ollama_kv_cache_type="q8_0",
                      ct_model_nfs=dict(src="nas.example.invalid:/export", path="/mnt/models"),
                      ct_runtime_ollama_serve_models_path="/mnt/models/ollama")
        original_mode = prefix.stat().st_mode
        self.render("ollama", install=True, **values)
        self.assertEqual(prefix.stat().st_mode, original_mode)
        for path in ("bin", "bin/ollama", "lib", "lib/ollama"):
            self.assertEqual((prefix / path).stat().st_mode & 0o777, 0o755)
        self.assertIn("changed=0", self.render("ollama", install=True, **values))
        env = (self.root / "env").read_text()
        self.assertIn("OLLAMA_NOPRUNE=true", env)
        self.assertIn("OLLAMA_KV_CACHE_TYPE=q8_0", env)
        self.assertIn(f"{prefix}/bin/ollama serve", (self.root / "service").read_text())
        values["ct_runtime_ollama_binary_sha256"] = "0" * 64
        self.assertIn("checksum", self.render("ollama", False, install=True, **values).lower())
        self.assertIn("flash attention", self.render("ollama", False, ct_runtime_ollama_kv_cache_type="q4_0"))
