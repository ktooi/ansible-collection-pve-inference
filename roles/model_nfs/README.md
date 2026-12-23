# model_nfs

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
