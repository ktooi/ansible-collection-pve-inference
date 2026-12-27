# Role: host_nvidia_gpu

## Purpose
Prepare NVIDIA GPU prerequisites on the Proxmox host, including kernel headers/DKMS checks, driver installation, module loading, and persistence daemon startup.

## Usage
```yaml
- hosts: pve_hosts
  become: true
  roles:
    - role: ktooi.pve_inference.host_nvidia_gpu
```

## Preparing a kernel update

On a host with a working NVIDIA installation, run the dedicated playbook after
installing a kernel update and **before rebooting**. Inspect the bootloader
selection separately. The default `latest` uses version sorting on the installed
`/boot/vmlinuz-*-pve` images. If the next boot is pinned or selected manually,
set `host_nvidia_gpu_kernel_target` to the full installed release.

```bash
ansible-playbook -i inventory/ playbooks/host_nvidia_kernel.yml --limit pve-node --check
ansible-playbook -i inventory/ playbooks/host_nvidia_kernel.yml --limit pve-node
```

- `--check` prints the header plan and verifies the existing build trees, modules
  and series packages. Missing prerequisites fail the check. It skips APT,
  DKMS builds, and index updates.
- Normal mode requires configured APT sources, current package lists, DKMS,
  kmod and Python 3. Review space on `/`, `/boot` and `/var/lib/dkms` first.
  It installs headers with removals forbidden, runs `dkms autoinstall` and
  `depmod` per release, and repeats verification. Header hooks and DKMS can
  build other registered modules. The playbook leaves the boot selection,
  driver package selection, running modules, services and guest lifecycle alone.
  It never requests a reboot.
- The default PVE policy installs a series package such as
  `proxmox-headers-6.8` so normal package upgrades can pull matching headers.
  Keep the series package up to date. Rerun the check for every new image,
  especially when switching series. Disabling tracking leaves installed packages
  in place. This playbook does not intercept manual reboots.
- Both paths require resolvable NVIDIA core and UVM files with matching kernel
  `vermagic` and driver versions. With an NVIDIA DKMS registration, the status
  must also be `installed` for each selected release. A successful check cannot
  predict Secure Boot acceptance, PCI resource allocation or device visibility.
- The full role applies the same checks before its existing reboot paths.
  After reboot verify the active release, `nvidia-smi -L` and the device nodes
  in each GPU CT. See [PCI and boot diagnostics](../../docs/troubleshooting-multi-gpu.md).

## Variables

| Variable | Description | Default | Allowed values |
|---|---|---|---|
| `host_nvidia_gpu_prereq_packages` | Build and DKMS prerequisite packages | `['build-essential','dkms','mokutil']` | Package list |
| `host_nvidia_gpu_header_packages` | Running kernel header packages | `proxmox-headers-<release>` on Debian 12+, legacy `pve-headers-<release>` otherwise | Package list |
| `host_nvidia_gpu_kernel_target` | Additional kernel to prepare alongside the running one | `latest` on PVE, `running` if the PVE requirement is disabled | `latest`, `running`, installed `*-pve` release |
| `host_nvidia_gpu_track_headers` | Install and verify a header metapackage for each selected series | Enabled when PVE and exact headers are required | Boolean |
| `host_nvidia_gpu_packages` | NVIDIA driver stack packages | `['nvidia-driver','nvidia-kernel-dkms','nvidia-smi','nvidia-persistenced','nvidia-modprobe']` | Package list |
| `host_nvidia_gpu_apt_default_release` | APT target release (`-t`) for NVIDIA-related installs | `""` | Empty or apt suite (e.g. `trixie-backports`) |
| `host_nvidia_gpu_require_apt_default_release` | Fail if configured target release is unavailable in apt sources | `false` | `true` / `false` |
| `host_nvidia_gpu_apt_force_ipv4` | Manage an IPv4-only transport override for all APT operations on this host | `false` | `true` / `false` |
| `host_nvidia_gpu_apt_force_ipv4_config_path` | Role-owned APT override file, removed when the option is disabled | `/etc/apt/apt.conf.d/99-pve-inference-ipv4` | Absolute path in an existing APT configuration directory |
| `host_nvidia_gpu_auto_select_open_kernel_module` | Prefer `nvidia-open-kernel-dkms` when available | `true` | `true` / `false` |
| `host_nvidia_gpu_min_driver_major_for_kernel_6_12_plus` | Minimum accepted `nvidia-driver` major for kernel `>=6.12` | `550` | Integer |
| `host_nvidia_gpu_min_installed_driver_major` | Enforce minimum installed driver major after install (`0` disables) | `0` | Integer |
| `host_nvidia_gpu_modules_standard` | Standard NVIDIA module names | `['nvidia','nvidia_uvm','nvidia_modeset','nvidia_drm']` | Module name list |
| `host_nvidia_gpu_modules_current` | Debian alias-based NVIDIA module names | `['nvidia-current','nvidia-current-uvm','nvidia-current-modeset','nvidia-current-drm']` | Module name list |
| `host_nvidia_gpu_enable_persistenced` | Enable/start `nvidia-persistenced` | `true` | `true` / `false` |
| `host_nvidia_gpu_fail_on_persistenced_start` | Fail role if `nvidia-persistenced` cannot be started | `true` | `true` / `false` |
| `host_nvidia_gpu_persistenced_user` | Service user expected by `nvidia-persistenced` | `nvidia-persistenced` | Existing/valid local user |
| `host_nvidia_gpu_persistenced_device_groups` | Supplemental groups granted to persistenced user for `/dev/nvidia*` access | `['video']` | Group name list |
| `host_nvidia_gpu_persistenced_run_as_root` | Run `nvidia-persistenced` as root via systemd override (avoids service-user device permission issues) | `true` | `true` / `false` |
| `host_nvidia_gpu_device_node_group` | Group ownership enforced for NVIDIA character devices under `/dev/nvidia*` | `video` | Existing local group |
| `host_nvidia_gpu_device_node_mode` | File mode enforced for NVIDIA character devices under `/dev/nvidia*` | `0660` | Octal mode string |
| `host_nvidia_gpu_allow_degraded_nvidia_smi_after_install` | Allow role to continue when pre-persistenced `nvidia-smi -L` probe fails (degraded mode) | `false` | `true` / `false` |
| `host_nvidia_gpu_auto_reboot_on_nvml_mismatch` | Auto-reboot host when `nvidia-smi` reports `Driver/library version mismatch` | `false` | `true` / `false` |
| `host_nvidia_gpu_manage_framebuffer_blacklist` | Manage `/etc/modprobe.d/host-nvidia-gpu-blacklist.conf` to blacklist `nouveau`/`nvidiafb` conflicts | `true` | `true` / `false` |
| `host_nvidia_gpu_reboot_after_framebuffer_blacklist` | Reboot automatically when framebuffer blacklist changed | `true` | `true` / `false` |
| `host_nvidia_gpu_post_reboot_delay` | Seconds to wait after automatic reboot before continuing tasks | `20` | Integer `>=0` |
| `host_nvidia_gpu_ensure_uvm_device_service` | Deploy/enable a boot-time oneshot service that creates core and UVM device nodes | `true` | `true` / `false` |
| `host_nvidia_gpu_uvm_device_service_name` | systemd unit name for UVM device recreation | `nvidia-uvm-devices.service` | Valid unit name |
| `host_nvidia_gpu_uvm_device_service_after` | Units that should start before UVM device recreation | `[systemd-modules-load.service]` | List of systemd unit names |
| `host_nvidia_gpu_uvm_device_service_before` | Units that should wait for UVM device recreation | `[pve-guests.service]` | List of systemd unit names |
| `host_nvidia_gpu_uvm_device_service_wanted_by` | Targets that pull in the UVM device recreation service | `[multi-user.target]` | List of systemd target names |
| `host_nvidia_gpu_uvm_device_wait_timeout` | Seconds to wait for `/dev/nvidiactl` and `/dev/nvidia-uvm` character devices | `30` | Integer `>=1` |
| `host_nvidia_gpu_power_limit_watts` | GPU power limit (watts) applied on host boot via `nvidia-smi -pl` | `""` (disabled) | Empty or integer string |
| `host_nvidia_gpu_power_limit_service_name` | systemd unit name for host power-limit apply job | `nvidia-power-limit.service` | Valid unit name |
| `host_nvidia_gpu_power_limit_script_path` | Path to generated host power-limit helper script | `/usr/local/sbin/host-apply-nvidia-power-limit.sh` | Absolute path |
| `host_nvidia_gpu_require_pve_kernel` | Enforce running `*-pve` kernel precondition | `true` | `true` / `false` |
| `host_nvidia_gpu_require_nvidia_devices` | Enforce `/dev/nvidia*` existence check | `true` | `true` / `false` |
| `host_nvidia_gpu_expected_gpu_count` | Require exactly this many GPUs in `nvidia-smi -L`; `0` disables the count check | `0` | Non-negative integer |
| `host_nvidia_gpu_block_proxmox_removal` | Abort if apt plan would remove `proxmox-ve` | `true` | `true` / `false` |
| `host_nvidia_gpu_require_exact_headers` | Require usable headers for each selected kernel | `true` | `true` / `false` |
| `host_nvidia_gpu_repository_source` | NVIDIA package source selector | `debian` | `debian`, `nvidia` |
| `host_nvidia_gpu_manage_nvidia_cuda_repo` | Manage NVIDIA CUDA apt repository from this role when source is `nvidia` | `false` | `true` / `false` |
| `host_nvidia_gpu_nvidia_cuda_repo_url` | NVIDIA CUDA repository URL (Debian 13 default) | `https://developer.download.nvidia.com/compute/cuda/repos/debian13/x86_64/` | Valid apt repo URL |
| `host_nvidia_gpu_nvidia_cuda_repo_keyring_deb_url` | NVIDIA CUDA keyring package URL | `https://developer.download.nvidia.com/compute/cuda/repos/debian13/x86_64/cuda-keyring_1.1-1_all.deb` | Valid URL |
| `host_nvidia_gpu_nvidia_cuda_repo_keyring_path` | Installed keyring path used for signed-by | `/usr/share/keyrings/cuda-archive-keyring.gpg` | Absolute path |
| `host_nvidia_gpu_nvidia_cuda_repo_list_filename` | apt sources list filename for NVIDIA repo | `nvidia-cuda` | filename without extension |
| `host_nvidia_gpu_use_cuda_drivers_meta` | Use NVIDIA repo `cuda-drivers` meta package instead of distro `nvidia-driver`/`nvidia-kernel-dkms` entries | `false` | `true` / `false` |
| `host_nvidia_gpu_install_cuda_toolkit` | Optionally install host CUDA toolkit (nvcc) for CT mount use-cases | `false` | `true` / `false` |
| `host_nvidia_gpu_cuda_toolkit_packages` | Toolkit packages used when `host_nvidia_gpu_install_cuda_toolkit=true` | `['nvidia-cuda-toolkit']` | Package list |
| `host_nvidia_gpu_cuda_home_hint` | Hint path used in warnings/assertions for host toolkit mount target | `/usr/local/cuda` | Absolute path |
| `host_nvidia_gpu_require_nvcc_when_toolkit_enabled` | Fail when toolkit provisioning is enabled but nvcc is still unavailable | `true` | `true` / `false` |

## Notes
- All enabled APT sources must refresh successfully before NVIDIA installation.
  A third-party source failure (for example Zabbix `NOSPLIT`) requires repairing
  that source first; see [APT troubleshooting](../../docs/troubleshooting-apt.md).
- If Ansible becomes `UNREACHABLE` while creating its remote temporary directory
  with `No space left on device`, check both free bytes and inodes on the affected
  filesystem. See [host storage recovery](../../docs/troubleshooting-host-storage.md).
- Core and UVM device nodes are requested separately. The role explicitly creates
  `/dev/nvidiactl` (minor 255) as well as `/dev/nvidia0` and UVM nodes, and includes
  helper exit codes in missing-node failures. See [device-node troubleshooting](../../docs/troubleshooting-nvidia-nodes.md).
- If the install simulation reports unmet NVIDIA/CUDA dependencies, inspect
  installed/candidate versions, holds, and a no-removal repair simulation before
  changing packages. See [NVIDIA package recovery](../../docs/troubleshooting-nvidia-packages.md).
- The role checks `dpkg --audit` before NVIDIA repository/package operations and
  stops on unfinished package state. Package repair remains an explicit host
  administration step; the role does not automatically upgrade or remove drivers
  to recover from an interrupted installation.
- If a one-off `apt-get -o Acquire::ForceIPv4=true --error-on=any update` succeeds
  after normal updates fail, set `host_nvidia_gpu_apt_force_ipv4: true` in this
  host's inventory to apply the workaround before CUDA repository bootstrap.
  This affects all APT operations on the host, keeps TLS/signature verification,
  and does not disable host or guest IPv6. Set it back to `false` and rerun the
  role to remove only the role-owned file; other APT overrides are preserved.
- This role validates implicit prerequisites (Debian family host, Proxmox kernel, exact headers, NVIDIA device nodes) and fails early if they are not met.
- The role simulates apt install and aborts when the plan would remove `proxmox-ve`.
- When `host_nvidia_gpu_apt_default_release` is set but unavailable in apt sources, the role warns and falls back to normal apt behavior unless strict mode is enabled.
- For modern PVE kernel lines (`>=6.12`), the role validates that apt provides a sufficiently new `nvidia-driver` candidate and fails early if not.
- When available, the role prefers `nvidia-open-kernel-dkms` over `nvidia-kernel-dkms` by default (configurable).
- The role attempts both `nvidia-*` and `nvidia-current-*` module sets when needed, and fails with DKMS/modprobe diagnostics only if both paths fail.
- If Secure Boot is enabled, ensure DKMS MOK enrollment is completed so NVIDIA modules can be loaded.

- The role also validates critical host CUDA nodes (`/dev/nvidiactl`, `/dev/nvidia-uvm`) are character devices before CT passthrough use.
- By default, this role also deploys a host boot-time oneshot unit (`nvidia-uvm-devices.service`) so `/dev/nvidia-uvm*` is recreated automatically after reboot. The unit runs before `pve-guests.service`. Ordering alone still allows guest startup after a failed unit. Check for regular-file placeholders in the CT after a host driver failure.
- When `host_nvidia_gpu_power_limit_watts` is set, the role deploys/enables `nvidia-power-limit.service` on host and applies `nvidia-smi -pm 1` + `nvidia-smi -pl <watts>`.
- To enforce a CUDA 12.8-class host baseline in automation, set `host_nvidia_gpu_min_installed_driver_major: 570`.
- If Debian official repositories do not provide a required driver major (for example 570+), set `host_nvidia_gpu_repository_source: nvidia` and `host_nvidia_gpu_manage_nvidia_cuda_repo: true` to let this role configure NVIDIA's official CUDA apt repository before package installation.
- If `nvidia-driver` still resolves to older distro packages, enable `host_nvidia_gpu_use_cuda_drivers_meta: true` so this role installs NVIDIA's `cuda-drivers` meta package path from the configured CUDA repository.
- If you plan to run CTs in host-CUDA mode and need `${CUDA_HOME}/bin/nvcc`, enable `host_nvidia_gpu_install_cuda_toolkit: true` so this role also provisions host-side toolkit binaries.
- PATH-based `nvcc` discovery uses a POSIX shell builtin and reports actual
  presence/absence before deciding whether optional toolkit installation is needed.
- A toolkit APT failure stops the role immediately and retains the original error.
  `host_nvidia_gpu_require_nvcc_when_toolkit_enabled: false` relaxes only the final
  compiler-availability check; it does not allow a failed package installation.
- When `host_nvidia_gpu_repository_source: nvidia` is selected and toolkit provisioning is enabled, this role auto-discovers the newest available `cuda-toolkit-<major>-<minor>` package from apt metadata and prefers it over Debian `nvidia-cuda-toolkit` naming.
- `nvidia-persistenced` start failure is treated as an error by default (`host_nvidia_gpu_fail_on_persistenced_start: true`) and the role includes `systemctl status` + `journalctl` output in the failure message for diagnosis. You can explicitly opt into warning-only continuation by setting `host_nvidia_gpu_fail_on_persistenced_start: false`.
- Before starting `nvidia-persistenced`, this role ensures the service user is present and appended to `host_nvidia_gpu_persistenced_device_groups` (default `video`) so it can open `/dev/nvidia*` nodes.
- The role also normalizes ownership/permissions of discovered NVIDIA character devices to `root:{{ host_nvidia_gpu_device_node_group }}` with mode `{{ host_nvidia_gpu_device_node_mode }}` before starting `nvidia-persistenced`.
- By default, this role installs a systemd override to run `nvidia-persistenced` as root (`host_nvidia_gpu_persistenced_run_as_root: true`) because some hosts fail device queries under the packaged unprivileged service user even when `/dev/nvidia*` exists and is group-readable/writable.
- The role now probes `nvidia-smi -L` before attempting `nvidia-persistenced`; if this probe fails, the role fails early with guidance to fix driver runtime readiness (typically reboot-after-driver-update or resolving kernel/userspace mismatch) before service startup.
- If you need one pass that configures packages/services before a planned reboot, set `host_nvidia_gpu_allow_degraded_nvidia_smi_after_install: true` to continue with a warning when the probe fails; rerun the role after reboot and return this setting to `false`.
- If `nvidia-smi` reports `Driver/library version mismatch`, you can set `host_nvidia_gpu_auto_reboot_on_nvml_mismatch: true` to let this role reboot host automatically, re-probe, and continue in a single run. After reboot, the role also retries `nvidia-modprobe`/`modprobe` + `nvidia-smi -L` to absorb short post-boot driver bring-up lag.
- NVML mismatch detection examines both stdout and stderr. Automatic reboot
  remains controlled by the existing explicit setting; inspect the loaded and
  on-disk module versions and DKMS state before enabling it.
- For a four-GPU host, set `host_nvidia_gpu_expected_gpu_count: 4` to require four
  GPUs in the final userspace inventory. This validates recognition; it does not
  rebind GPUs assigned to another driver or create driver registrations. See
  [multi-GPU troubleshooting](../../docs/troubleshooting-multi-gpu.md) for comparing
  PCI visibility, driver binding, NVML versions, and library context.
- By default, the role blacklists `nouveau` and `nvidiafb` via `/etc/modprobe.d/host-nvidia-gpu-blacklist.conf` and runs `update-initramfs -u -k <release>` for each selected kernel when the file changes. This addresses failures where logs show `GPU ... is already bound to nvidiafb`. A reboot is then triggered by default (`host_nvidia_gpu_reboot_after_framebuffer_blacklist: true`) so blacklist changes are actually applied.

### Boot ordering for CT GPU passthrough

If a GPU CT starts before the PVE host has recreated `/dev/nvidia-uvm*`, LXC can bind-mount placeholder regular files into the CT. Inside the CT this commonly appears as mode `----------` for `/dev/nvidia-uvm` and `/dev/nvidia-uvm-tools`, and CUDA runtimes such as vLLM may fail until the CT is restarted.

Keep `host_nvidia_gpu_ensure_uvm_device_service: true` on GPU CT hosts. The generated `nvidia-uvm-devices.service` runs `nvidia-modprobe -c=0 -c=255` and then `nvidia-modprobe -u -c=0`, waits for `/dev/nvidiactl` and `/dev/nvidia-uvm` to become character devices, and starts before `pve-guests.service` by default. If your site starts GPU CTs through another host-side unit, add that unit name to `host_nvidia_gpu_uvm_device_service_before`.
