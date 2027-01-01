"""Small OpenAI JSON request router with streamed responses and per-model health."""

import asyncio
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import hmac
import json
from pathlib import Path
import time

import aiohttp
from aiohttp import web


@dataclass
class Worker:
    name: str
    url: str
    healthy: bool = False
    failures: int = 0
    active: int = 0
    last_used: int = 0


def error(status, message):
    return web.json_response({"error": {"message": message, "code": status}}, status=status)


class Router:
    def __init__(self, policy, backends, api_key=""):
        self.policy = policy
        self.key = ("Bearer " + api_key).encode() if api_key else None
        self.pools = {}
        self.sequence = 0
        self.sessions = {}
        for entry in backends:
            worker = Worker(entry["name"], f'http://{entry["host"]}:{entry["port"]}')
            self.pools.setdefault(entry["model"], []).append(worker)

    async def probe(self, worker):
        check = self.policy["health_check"]
        try:
            async with self.client.get(worker.url + check["path"], timeout=check["timeout"],
                                       allow_redirects=False) as response:
                if response.status == 200:
                    worker.healthy = True
                    worker.failures = 0
                    return
        except (aiohttp.ClientError, asyncio.TimeoutError):
            pass
        worker.failures += 1
        if worker.failures >= check["failures"]:
            worker.healthy = False

    async def monitor(self):
        while True:
            await asyncio.gather(*(self.probe(w) for pool in self.pools.values() for w in pool))
            await asyncio.sleep(self.policy["health_check"]["interval"])

    async def lifespan(self, app):
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=self.policy["read_timeout"])
        async with aiohttp.ClientSession(timeout=timeout, cookie_jar=aiohttp.DummyCookieJar()) as self.client:
            task = asyncio.create_task(self.monitor())
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    def available(self):
        return [name for name, pool in self.pools.items() if any(w.healthy for w in pool)]

    async def health(self, request):
        ready = len(self.available()) == len(self.pools)
        return web.json_response({"status": "ok" if ready else "degraded"}, status=200 if ready else 503)

    def authorized(self, request):
        return not self.key or hmac.compare_digest(self.key, request.headers.get("Authorization", "").encode())

    async def models(self, request):
        if not self.authorized(request):
            return error(401, "Invalid bearer key")
        data = [dict(id=name, object="model", owned_by="local") for name in self.available()]
        return web.json_response(dict(object="list", data=data))

    def session_id(self, headers):
        for name in (self.policy["affinity_header"], *self.policy.get("affinity_fallback_headers", [])):
            value = headers.get(name, "").strip()
            if value:
                return value
        return None

    def choose(self, model, candidates, session):
        if session and self.policy["strategy"] == "consistent_hash":
            # Rendezvous hashing keeps assignments stable across reordering and unrelated failures.
            return max(candidates, key=lambda w: hashlib.sha256((session + "\0" + w.name).encode()).digest())
        if session and self.policy["strategy"] == "sticky_least_connections":
            # Selection and active++ run on the event loop without yielding.
            # A busy replica keeps existing sessions. New ones prefer idle replicas.
            pool = self.sessions.setdefault(model, OrderedDict())
            now = time.monotonic()
            while pool and next(iter(pool.values()))[0] <= now:
                pool.popitem(last=False)
            key = hashlib.sha256(session.encode()).digest()
            _, worker = pool.pop(key, (0, None))
            if worker not in candidates:
                worker = min(candidates, key=lambda w: (w.active, w.last_used))
            pool[key] = (now + self.policy["session_ttl"], worker)
            if len(pool) > self.policy["max_sessions_per_model"]:
                pool.popitem(last=False)
            return worker
        return min(candidates, key=lambda w: (w.active, w.last_used))

    async def inference(self, request):
        if not self.authorized(request):
            return error(401, "Invalid bearer key")
        if request.content_type != "application/json" or request.headers.get("Content-Encoding", "identity") != "identity":
            return error(415, "Expected uncompressed JSON")
        raw = await request.read()
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            return error(400, "Invalid JSON")
        if not isinstance(body, dict) or not isinstance(body.get("model"), str):
            return error(400, "Missing model")
        model = body["model"]
        del body
        if model not in self.pools:
            return error(404, "Unknown model")
        candidates = [w for w in self.pools[model] if w.healthy]
        if not candidates:
            return error(503, "No healthy replica for this model")

        worker = self.choose(model, candidates, self.session_id(request.headers))
        self.sequence += 1
        worker.last_used = self.sequence
        worker.active += 1
        output = None
        try:
            headers = {k: request.headers[k] for k in ("Content-Type", "Authorization", "Accept") if k in request.headers}
            # Never replay a POST. A failed request may already have started generating.
            async with self.client.post(worker.url + request.path, data=raw, headers=headers,
                                        allow_redirects=False) as response:
                public = {k: response.headers[k] for k in ("Content-Type", "Cache-Control", "Retry-After",
                                                          "X-Request-ID") if k in response.headers}
                if self.policy.get("expose_worker"):
                    public["X-Inference-Worker"] = worker.name
                output = web.StreamResponse(status=response.status, headers=public)
                await output.prepare(request)
                async for chunk in response.content.iter_any():
                    await output.write(chunk)
                await output.write_eof()
                return output
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            if isinstance(exc, aiohttp.ClientConnectorError):
                # Exclude a refused listener until its next successful probe.
                worker.healthy = False
            if output is not None and output.prepared:
                # Abort a broken stream without synthesizing a successful end marker.
                if request.transport:
                    request.transport.close()
                return output
            return error(502, "Backend connection failed")
        finally:
            worker.active -= 1

    def application(self):
        app = web.Application(client_max_size=self.policy["max_request_mib"] * 1024**2)
        app.cleanup_ctx.append(self.lifespan)
        app.router.add_get("/health", self.health)
        app.router.add_get("/v1/models", self.models)
        for path in ("/v1/chat/completions", "/v1/completions", "/v1/embeddings"):
            app.router.add_post(path, self.inference)
        return app


if __name__ == "__main__":
    router = Router(**json.loads(Path(__file__).with_name("config.json").read_text()))
    web.run_app(router.application(), host=router.policy["bind_host"], port=router.policy["port"],
                access_log=None, handler_cancellation=True)
