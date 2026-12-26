# Alpine management image checks

Run from `examples/alpine-k3s`. Use Linux x86_64, Python 3.10+, sqlite3,
curl, Docker and Packer 1.9.4 (built-in null builder). Keep the cache and
artifacts outside the checkout. No cloud credentials are used.

## Build

```sh
set -eu
export CHECKPOINT_DISABLE=1
work=$(mktemp -d)
python3 -B -m unittest discover -s management/checks
python3 -B management/prepare.py fetch --inputs "$work/inputs"
python3 -B management/prepare.py verify --inputs "$work/inputs"
packer validate -var inputs="$work/inputs" -var output="$work/release" management.pkr.hcl
packer build -var inputs="$work/inputs" -var output="$work/release" management.pkr.hcl
qemu-img check "$work/release/management.qcow2"
```

Only acquisition needs a network. An optional `ALPINE_REGISTRY` hostname
selects a Docker mirror for the same locked image digest. For a preloaded
cache skip fetch, supply the exact files listed by `../base.lock` under
`tools/`, `guest/` and the cache root (K3s). Keep the selected registry
consistent when preloading the Docker image and building. Verify checks
file hashes and rejects additional files. The assembly container has no
network, host mounts or attached devices. It checks APK signatures and
scans the assembled filesystem for runtime identities and a synthetic
marker before packaging. The null builder writes the independent disk
and `management.json` via shell-local. The JSON includes the SHA-256 of
this disk. Filesystem UUIDs and timestamps vary across builds.

## Isolated boot

1. Use two new QCOW2 overlays backed by the read-only artifact. For each
   use an x86_64 BIOS VM, two vCPUs, 3 GiB memory, VirtIO disk and one
   VirtIO NIC. Provide an isolated network with DHCPv4 including a default
   router. No external traffic or platform credentials are needed. Do not
   attach registration media. Restrict the graphical console to the
   intended administrator **before boot**. The VM trusts the console
   access policy. The first console user sets a unique instance password
   on tty1 and then logs in as root. There is no SSH service.
2. Wait for image import, run the checks below on each VM, and compare
   machine-id and server CA fingerprints locally. They must differ between
   instances. Record only the comparison result. Require every Deployment
   and DaemonSet ready, Helm Jobs complete, and a running non-root process.
3. Create a synthetic Secret on A only. Confirm B lacks it, then power off
   A cleanly and boot the **same overlay**. Repeat readiness, compare both
   fingerprints to their previous values and confirm the Secret persists.
   Keep credentials, keys and fingerprints out of the evidence. Destroy
   overlays after shutdown. A Secret tests datastore continuity only.
   Platform registration, console authorization and disaster recovery
   need their own acceptance outside this offline test.

```sh
ip -4 addr show dev eth0
management-api "$assigned_ipv4"  # set from eth0 above
k3s kubectl get nodes
k3s kubectl get deployment,daemonset,job,pod -A
ps -o user,comm | grep -E 'metrics-server|coredns'
sha256sum /etc/machine-id /var/lib/rancher/k3s/server/tls/server-ca.crt
# A only
k3s kubectl create secret generic test-guard --from-literal=test=synthetic
# A should print its name. B should print nothing.
k3s kubectl get secret test-guard --ignore-not-found -o name
```

The start guard refuses interrupted or unreadable state. Preserve the
original disk and restore known-good state before retrying. Do not delete
the guard or allow a second process to initialize a new server.
