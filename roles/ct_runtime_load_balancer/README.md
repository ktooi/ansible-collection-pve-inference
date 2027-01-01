# ct_runtime_load_balancer

Expose several OpenAI-compatible text servers through one HTTP endpoint.
The role runs a small Python service with the distribution's `python3-aiohttp`
package on Debian 13 or Ubuntu 24.04. Backend installation, GPU checks and
process supervision stay with the runtime roles.

## Usage

For chonk.cpp, use the [integrated example](../../examples/chonkcpp/instances.yml).
The runtime supplies the verified worker addresses, public model IDs and key.
Other runtimes can use the role independently in a play after their workers
are ready.

```yaml
- hosts: ct_targets
  become: true
  roles:
    - role: ktooi.pve_inference.ct_runtime_load_balancer
      ct_runtime_load_balancer_name: chat
      ct_runtime_load_balancer_config:
        enabled: true
        port: 8400
        affinity_header: X-Session-Affinity
      ct_runtime_load_balancer_backends:
        - {name: first, model: chat, host: 127.0.0.1, port: 8401}
        - {name: second, model: chat, host: 127.0.0.1, port: 8402}
```

Each backend needs a unique name and IPv4 address/port pair. Use the
same model ID and compatible context limits on every member of a pool.
The configured ID must match the API model accepted by that server.
Use a distinct frontend port. The service is
`pve-inference-lb-<name>.service`. Reapplying with `enabled: false` stops
it and removes its unit, code and private configuration. The system account
and distribution package remain installed.

## Controls

`ct_runtime_load_balancer_config` accepts the following overrides to
[the defaults](defaults/main.yml).

| Key | Default | Behavior |
|---|---|---|
| `enabled` | false | Manage an active listener. |
| `bind_host`, `port` | `127.0.0.1`, 8320 | Local IPv4 listener. |
| `strategy` | `consistent_hash` | Rendezvous hashing by session across healthy workers of the requested model. Use `sticky_least_connections` for load-aware session placement or `least_connections` to ignore affinity. |
| `affinity_header` | `X-OpenCode-Session-Id` | One case-insensitive header supplied by the client. |
| `affinity_fallback_headers` | [] | Check these headers in order if the primary value is empty. |
| `session_ttl` | 3600 | Seconds after the last sticky request starts. |
| `max_sessions_per_model` | 4096 | Sticky assignments per model. Evict the least recently used first. |
| `expose_worker` | false | Include the worker name in the response header `X-Inference-Worker` for diagnostics. |
| `fallback_strategy` | `least_connections` | When the header is missing or empty, select the worker with the fewest in-flight requests. Ties favor the least recently used worker. |
| `health_check` | `{path: /health, interval: 10, failures: 3, timeout: 5}` | Probe each worker by GET. HTTP 200 enables routing. Consecutive failures remove a worker until the next success. Times are seconds. |
| `max_request_mib` | 32 | Body limit for uncompressed JSON. The router reads the body to select the pool. |
| `read_timeout` | 1800 | Maximum seconds between backend reads, including time to first data. |

Set `ct_runtime_load_balancer_api_key` from Vault to require the same bearer
key for all models. The router forwards the caller's Authorization header
to the selected backend. Health endpoints must work without credentials.
The shared `/etc/pve-inference` parent is `root:root` with mode `0711`.
The router directory `lb-<name>` (mode `0750`) and its `config.json`
(mode `0640`) belong to root and the dedicated router group. Keep runtime
accounts outside that group to protect the bearer key.
Use trusted backend addresses and keep workers on loopback where possible.
Protect remote access with a TLS proxy and authentication. The router
does not log request bodies or maintain a session database.

## Load-aware session placement

With `sticky_least_connections`, the first request for a model and session
selects a healthy worker with the fewest outstanding requests, including
streams. Ties favor the least recently used worker. Later requests keep that
worker while healthy, even if busy. A request after a failure can reassign
the session and the replacement keeps it after recovery. A refused connection
marks the worker unavailable until a successful probe. The router never retries
a POST. Use a different ID per conversation and a stable ID for each turn.

Assignments use a digest of the first nonempty header and live in memory.
Expiry, eviction or a router restart can change placement. Workers do not
transfer KV state. The [chonk.cpp example](../../examples/chonkcpp/shared-experts.yml)
checks `X-OpenCode-Session-Id` first so child sessions with distinct IDs
can spread across replicas even when they share a parent affinity value.

## API and failover

- `GET /health` returns 200 when every pool has a healthy worker, otherwise
  503. Pools with healthy members continue handling requests.
- `GET /v1/models` lists the available model IDs. POST JSON with `model` to
  `/v1/chat/completions`, `/v1/completions` or `/v1/embeddings`, subject
  to backend support. Native endpoints such as `/props` stay on each worker.
- Unknown models return 404. An unavailable pool returns 503. A transport
  failure before response headers returns 502. Backend statuses and SSE
  chunks pass through. An interrupted stream terminates without replay.
- Affinity improves cache reuse. Requests can move when pool membership or
  health changes. Clients should send complete history on each turn. A
  shared session header groups related calls only when clients send it.
  Headers used by parent and child sessions may differ.

Run `python -m pytest tests/test_runtime_load_balancer.py` with PyYAML and
aiohttp installed to exercise routing against local HTTP servers.
