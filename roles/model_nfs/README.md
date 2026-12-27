# model_nfs

For runtime deployments use the [common `ct_model_nfs` example](../../examples/model-nfs/README.md).
The `runtime` task entry point checks a PVE bind by default. With
`mount_in_ct: true` it invokes the client tasks below. Use the same mapping
with `playbooks/model_storage.yml` to attach a PVE bind. Avoid mixing the
runtime mapping with lower-level `model_nfs_*` extra vars.

## Standalone NFS client

Mount an existing export on a Debian-family NFS client with systemd. Use this
role as root on the PVE node or inside a guest already permitted to mount NFS.
The client needs Python 3 and util-linux. The controller needs
`ansible.posix` (declared in galaxy.yml).

```yaml
- hosts: model_clients
  become: true
  roles:
    - role: ktooi.pve_inference.model_nfs
      model_nfs_src: nas.example.invalid:/exports/models
      model_nfs_path: /mnt/models
      model_nfs_read_only: true
      model_nfs_version: "4.1"
```

Supply a DNS name or IPv4 address plus export path and a dedicated absolute
client path without symlinks. The default is read-only NFS 4.1. Supported
version settings are `"3"`, `"4"`, `"4.0"`, `"4.1"` and `"4.2"`.
The role installs nfs-common, persists the mount in fstab and uses
`hard,_netdev,nofail,nodev,nosuid,noexec`. A disconnected server can block
reads. Use an available, trusted server and monitor the mount.

The role refuses conflicting sources, duplicate entries, a different live
access mode and nonempty local directories. It manages options on a matching
fstab entry. Unmount during maintenance before changing the version or access
mode. Changing exports also requires retiring the old entry. Check mode inspects
the existing configuration without installing packages or contacting the new
server. No exports, ACLs, CT permissions or data are provisioned by this role.

## LXC and AppArmor

A privileged CT can still be confined by the PVE generated AppArmor profile.
The default profile can reject an NFS mount before it reaches the server.
A working TCP connection to port 2049 does not test this permission.

On a mount failure the role retains the mount error and checks recent local
kernel messages for an AppArmor mount denial matching this LXC profile,
export and destination. Guests often cannot see these messages. When the
result is inconclusive, correlate the attempt on the **PVE node**.

```bash
journalctl -k -b --since '10 minutes ago' --no-pager | grep 'apparmor="DENIED"' | grep 'operation="mount"'
pct config "$vmid" --current 1
pct pending "$vmid"
```

Check the CT profile, `fstype="nfs"` or `"nfs4"`, `srcname` and `name`.
Other denials or the words "access denied by server" alone do not establish
the cause. Also check the export ACL, path, protocol and client address.
Do not grant kernel log access to the guest for diagnostics.

Use a PVE bind for unprivileged CTs. For a trusted privileged CT, the
[ct_instance opt-in](../ct_instance/README.md#direct-nfs-mounts-in-a-privileged-ct)
allows the NFS filesystem type while retaining the generated profile.
This client role never edits the PVE host from a guest.
