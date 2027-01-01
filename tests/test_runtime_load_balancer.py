"""Run the real router against local HTTP backends, including an open SSE generation."""

import asyncio
import json
from pathlib import Path
import runpy
import unittest

import yaml

try:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
except ImportError:
    web = None

ROLE = Path(__file__).resolve().parents[1] / "roles/ct_runtime_load_balancer"
CHAT = "/v1/chat/completions"


@unittest.skipUnless(web, "install aiohttp to run proxy integration tests")
class RouterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.down = set()
        self.posts = []
        self.finish = asyncio.Event()
        self.auth = {"Authorization": "Bearer test-key"}
        endpoints = []
        for name, model in (("a", "one"), ("b", "one"), ("c", "two")):
            async def respond(request, worker=name):
                if request.path == "/health":
                    return web.Response(status=503 if worker in self.down else 200)
                raw = await request.read()
                self.posts.append((worker, request.headers.get("Authorization"), raw))
                body = json.loads(raw)
                if body.get("stream"):
                    result = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
                    await result.prepare(request)
                    await result.write(b"data: " + worker.encode() + b"\n\n")
                    await self.finish.wait()
                    await result.write(b"data: [DONE]\n\n")
                    return result
                if body.get("error"):
                    return web.Response(status=429, headers={"Retry-After": "2"}, body=b"busy")
                return web.json_response({"worker": worker})

            app = web.Application()
            app.router.add_get("/health", respond)
            app.router.add_post(CHAT, respond)
            server = TestServer(app)
            await server.start_server()
            self.addAsyncCleanup(server.close)
            endpoints.append(dict(name=name, model=model, host="127.0.0.1", port=server.port))

        policy = yaml.safe_load((ROLE / "defaults/main.yml").read_text())["ct_runtime_load_balancer_defaults"]
        policy["max_request_mib"] = 1
        policy["health_check"].update(interval=3600, failures=2)
        router = runpy.run_path(str(ROLE / "files/router.py"))["Router"]
        self.router = router(policy, endpoints, "test-key")
        self.client = TestClient(TestServer(self.router.application()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.addCleanup(self.finish.set)
        for _ in range(100):
            if all(w.healthy for pool in self.router.pools.values() for w in pool):
                break
            await asyncio.sleep(.01)
        self.assertEqual(self.router.available(), ["one", "two"])

    async def choose(self, model="one", **headers):
        result = await self.client.post(CHAT, headers={**self.auth, **headers}, json={"model": model})
        self.assertEqual(result.status, 200)
        return (await result.json())["worker"]

    async def test_sticky_health_and_model_isolation(self):
        session = {"x-opencode-session-id": "test-session"}
        original = await self.choose(**session)
        self.router.pools["one"].reverse()
        self.assertEqual(await self.choose(**session), original)
        self.assertEqual(await self.choose("two", **session), "c")
        target = next(w for w in self.router.pools["one"] if w.name == original)
        self.down.add(original)
        await self.router.probe(target)
        self.assertTrue(target.healthy)
        await self.router.probe(target)
        self.assertNotEqual(await self.choose(**session), original)
        self.down.clear()
        await self.router.probe(target)
        self.assertEqual(await self.choose(**session), original)
        self.router.pools["two"][0].healthy = False
        self.assertEqual((await self.client.get("/health")).status, 503)
        models = await self.client.get("/v1/models", headers=self.auth)
        self.assertEqual([m["id"] for m in (await models.json())["data"]], ["one"])
        result = await self.client.post(CHAT, headers=self.auth, json={"model": "two"})
        self.assertEqual(result.status, 503)
        self.assertEqual(await self.choose(**session), original)
        self.router.policy["affinity_header"] = "X-Session-Affinity"
        self.assertEqual(await self.choose(**{"X-Session-Affinity": "test-session"}), original)

    async def test_session_load_and_failover(self):
        self.router.policy.update(strategy="sticky_least_connections", expose_worker=True,
                                  affinity_fallback_headers=["X-Session-Id", "X-Session-Affinity"])
        parent = {"X-OpenCode-Session-Id": "parent"}
        result = await self.client.post(CHAT, headers={**self.auth, **parent}, json={"model": "one", "stream": True})
        self.assertEqual(result.headers["X-Inference-Worker"], "a")
        self.assertEqual(await self.choose(**{"x-session-id": "parent"}), "a")
        for name in ("child1", "child2"):
            self.assertEqual(await self.choose(**{"x-opencode-session-id": name, "x-session-affinity": "parent"}), "b")
        self.assertEqual(await self.choose("two", **parent), "c")
        self.finish.set()
        await result.read()
        first = self.router.pools["one"][0]
        first.healthy = False
        self.assertEqual(await self.choose(**parent), "b")
        first.healthy = True
        self.assertEqual(await self.choose(**parent), "b")
        self.assertEqual(await self.choose(**{"x-session-id": "fresh"}), "a")

    async def test_sticky_lru_and_expiry(self):
        self.router.policy.update(strategy="sticky_least_connections", max_sessions_per_model=2)
        async def session(value):
            return await self.choose(**{"x-opencode-session-id": value})

        self.assertEqual([await session(name) for name in ("1", "2", "1", "3")], ["a", "b", "a", "b"])
        pool = self.router.sessions["one"]
        self.assertEqual(len(pool), 2)
        self.assertEqual(await session("2"), "a")  # 2 was evicted.
        for key, (_, worker) in pool.items():
            pool[key] = (0, worker)
        self.assertEqual(await session("2"), "b")
        self.assertEqual(len(pool), 1)
        await self.choose()
        self.assertEqual(len(pool), 1)

    async def test_four_opencode_sessions_with_common_parent(self):
        profile = yaml.safe_load((ROLE.parents[1] / "examples/chonkcpp/shared-experts.yml").read_text())
        policy = {**self.router.policy, **profile["ct_runtime_chonkcpp_load_balancer"]}
        workers = profile["ct_runtime_chonkcpp_instances"]
        model = "nemochonk-nano"
        endpoints = [dict(name=w["name"], host="127.0.0.1", port=w["port"], model=w["model_ref"]) for w in workers]
        router = type(self.router)(policy, endpoints)
        for worker in router.pools[model]:
            worker.healthy = True
        requests = [{"X-Session-Id": "root", "X-OpenCode-Session-Id": f"child-{i}"} for i in range(4)]
        for reqs in (requests, reversed(requests)):
            for header in reqs:
                worker = router.choose(model, router.pools[model], router.session_id(header))
                router.sequence += 1
                worker.last_used = router.sequence
                self.assertEqual(worker.name, "nano-gpu" + header["X-OpenCode-Session-Id"][-1])

    async def test_least_connections_during_unbuffered_stream(self):
        result = await self.client.post(CHAT, headers=self.auth, json={"model": "one", "stream": True})
        self.assertEqual(result.content_type, "text/event-stream")
        self.assertEqual(await asyncio.wait_for(result.content.readline(), 2), b"data: a\n")
        self.assertEqual(await self.choose(), "b")
        self.assertEqual(await self.choose(), "b")
        self.finish.set()
        self.assertIn(b"[DONE]", await result.read())
        self.assertEqual(await self.choose(), "a")
        self.assertEqual(sum(w.active for w in self.router.pools["one"]), 0)

    async def test_auth_bounds_and_no_replay(self):
        self.assertEqual((await self.client.get("/v1/models")).status, 401)
        self.assertEqual((await self.client.post(CHAT, json={"model": "one"})).status, 401)
        for body, status in (({}, 400), ([], 400), ({"model": "other"}, 404)):
            response = await self.client.post(CHAT, headers=self.auth, json=body)
            self.assertEqual(response.status, status)
        large = await self.client.post(CHAT, headers=self.auth, json={"model": "two", "prompt": "x" * 1024**2})
        self.assertEqual(large.status, 413)
        self.assertEqual(self.posts, [])
        raw = b'{ "model": "two", "error": true }'
        result = await self.client.post(CHAT, headers={**self.auth, "Content-Type": "application/json"}, data=raw)
        self.assertEqual(result.status, 429)
        self.assertEqual(result.headers["Retry-After"], "2")
        self.assertEqual(await result.read(), b"busy")
        self.assertEqual(self.posts, [("c", "Bearer test-key", raw)])
