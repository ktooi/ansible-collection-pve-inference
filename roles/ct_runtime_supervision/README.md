# ct_runtime_supervision

The runtime playbooks call this role inside the guest. It can wait for CUDA at
each service start and recover a worker when its HTTP server stays alive.
Each service has its own scripts, systemd units and failure counter.

## Configuration

Set `ct_runtime_supervision` in the inventory of the target CT and run its
usual runtime playbook. For a CUDA service with a long model load, for example,

```yaml
ct_runtime_supervision:
  gpu_check_enabled: true
  gpu_wait_timeout: 120
  gpu_wait_interval: 5
  watchdog_enabled: true
  watchdog_startup_grace_period: 900
  watchdog_interval: 30
  watchdog_timeout: 5
  watchdog_failure_threshold: 3
```

Both features default to **on for Merlin and Strata**. Muse keeps its watchdog on and its
startup GPU check off. Other runtimes opt in independently to each
feature. Existing Muse and Strata variables still work. An explicit key in
`ct_runtime_supervision` takes precedence over the corresponding runtime
variable. Omitted keys use the runtime's settings and then the common defaults.

| Key | Default | Effect |
| --- | --- | --- |
| `gpu_check_enabled` | Merlin and Strata | Require a successful CUDA probe before the service starts |
| `gpu_wait_timeout` | 120 | Total retry budget in seconds. Zero runs a single probe |
| `gpu_wait_interval` | 5 | Seconds between attempts |
| `gpu_min_devices` | 0 | Additional minimum visible count (0–256). Zero uses the runtime selection |
| `watchdog_enabled` | Merlin, Strata and Muse | Install the service health timer |
| `watchdog_interval` | 30 | Seconds from activation and between completed checks |
| `watchdog_timeout` | 5 | Deadline in seconds for one HTTP check |
| `watchdog_failure_threshold` | 3 | Consecutive failed checks for the same service activation |
| `watchdog_startup_grace_period` | 600, Muse 300, Merlin 1200 | Seconds after activation before counting failures |
| `start_limit_interval_sec` | 600 | systemd start limit window in seconds. Zero disables rate limiting |
| `start_limit_burst` | 3 | Allowed starts within the window, including the first start |

Use YAML booleans and integer values. Set the grace period longer than the
slowest expected cold start. The common start limits apply when supervision
is active. Muse retains the existing systemd defaults with just the legacy
watchdog unless you specify a limit. The runtime unit still owns `Restart=`
and `RestartSec=`.

## Runtime checks

| Runtime | CUDA ordinals when enabled | HTTP GET and success condition |
| --- | --- | --- |
| Merlin | Four selected GPU indices | `/health` using the vLLM profile |
| Strata | Selected IDs with virtual memory management support | `/health` with status `ok`, expected model, family and `loaded: true` on Python or matching `arch` on native Nano |
| Muse | First visible device | `/health` with status `ok` |
| chonk.cpp | Selected GPU index | `/health` with status `ok` |
| sd.cpp | Minimum count and explicit `cudaN` placements, skipped on CPU | `/sdcpp/v1/models/status` with state `configured` or legacy `ready` |
| vLLM | Core TP × PP, one for Omni, skipped for non-CUDA devices | `/health` |
| SGLang | Tensor parallel size | `/health` |
| TGI | First visible device | `/health` |
| Ollama | First visible device | `/api/version` with a nonempty version |

Enable GPU checks only on NVIDIA deployments. SGLang, TGI and Ollama can
select other backends through their own configuration. Set `gpu_min_devices`
when extra launch arguments require more devices. The probe uses the service
user and systemd environment, including `CUDA_VISIBLE_DEVICES`. Each retry
gets a fresh process. It calls the CUDA driver without loading weights or
reserving VRAM. Deployment-time checks for model, driver, storage or build
compatibility still run separately.

All HTTP checks require status 200. The timer connects directly to the
configured listener, using loopback for wildcard addresses. It sends no API
keys, follows no redirects and bypasses proxies. Verify that the endpoint is
accessible without authentication. A listening server can still have a
failed generation request. The probe does not exercise generation or verify
that an idle Ollama model remains resident. Native Strata Nano can block
during generation, so a timeout after sending the request is tolerated there.

## Operation and removal

The managed `50-pve-inference.conf` drop-in appends the CUDA check after
existing mount checks. A change to supervision alone does not restart the
loaded model. The GPU check runs on the next start. Watchdog updates apply
to the timer immediately.

For probes in the default location the role sets `/etc/pve-inference` to
`root:root` mode `0711`. Service accounts can reach their scripts without
listing the parent or reading private router settings. Reapplying the role
repairs the parent permissions even if the router is disabled. Custom
probe directories remain under the calling runtime's control.

For example, inspect a vLLM service in the guest with

```bash
unit=vllm
systemctl cat "$unit.service"
systemctl list-timers "$unit-watchdog.timer"
journalctl -b -u "$unit.service" -u "$unit-watchdog.service" -n 60 --no-pager
```

The watchdog only requests a restart if the same activation is still
running. Manual stops, queued jobs and start limits are respected. Check
the host driver, CT bind mounts, permissions and GPU selection before
resetting a failed unit. An empty regular file at a device path may require
repairing host passthrough and a planned CT stop/start. This role does not
manage PVE devices or restart guests.

To remove both features, reapply the same runtime and service name with

```yaml
ct_runtime_supervision:
  gpu_check_enabled: false
  watchdog_enabled: false
```

Removing the mapping alone leaves previously managed files in place on
opt-in runtimes. Disable supervision before renaming or retiring a service.
The chonk.cpp role calls `tasks_from: retire` automatically for workers
removed from its deployment. That task removes only managed probes, timers
and drop-ins for the specified unit in the default supervision directory.
