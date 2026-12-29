# Alpine management image checks

Run from `examples/alpine-k3s`. Use Linux x86_64, Python 3.11+, PyYAML with libyaml, strace, sqlite3,
curl, Docker and Packer 1.9.4 (built-in null builder). Keep the cache and
artifacts outside the checkout. No cloud credentials are used.

## Build

```sh
set -eu
export CHECKPOINT_DISABLE=1
work=$(mktemp -d)
python3 -B -m unittest discover -s management/checks
management/checks/install.sh
python3 -B management/prepare.py fetch --inputs "$work/inputs"
python3 -B management/prepare.py verify --inputs "$work/inputs"
# UPSTREAM and PROVIDER_RELEASE are independently verified local sources.
management/checks/bundle.sh "$work/inputs" "$UPSTREAM" "$PROVIDER_RELEASE" "$work/checked"
set -- -var inputs="$work/inputs" -var bundle="$work/checked/bundle" \
    -var output="$work/release" management.pkr.hcl
packer validate "$@"
packer build "$@"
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

## Dual-platform candidate

The default build keeps the original v0.1.0 release pins. For v0.2.0,
verify the Provider source build, its complete inventory and executable
digests against the independently approved release before running any
bundle tool. Supply a separate protected materials lock. Its structure
matches `materials.lock`. The changes allowed by `bundle.candidate_lock`
are the new Provider directory, its inventory hash and OCI digest, and the
pinned repack of the upstream OCI archive with the same images. All other
versions and payloads remain fixed. Keep the lock and the approved digest
outside the input release and the output directory.

```sh
management/checks/bundle.sh --candidate "$APPROVED_LOCK" "$work/inputs" \
    "$UPSTREAM" "$PROVIDER_RELEASE" "$work/candidate"
```

Both runs must agree on inventories and byte counts. Each run compares
the Cloud and ZSvirt flavor against its corresponding offline Go render.
After independent review of both runs, pass the approved lowercase SHA256
of the candidate bundle's `SHA256SUMS` as an additional Packer variable
`-var candidate_sha256="$APPROVED_DIGEST"` and use
`-var bundle="$work/candidate/bundle"`. Never obtain the approval value
from the same untrusted input during the build. Both admission examples
must pass a server dry run on boot. No example is persisted.

## Admission and recovery

The build pins the digest of the complete bundle inventory. It adds a release
annotation to Deployments and CRDs in the generated installation stages.
The original bundle stays intact under `/opt/capz`. The management guest
never runs clusterctl, and never applies the workload CNI. Its background
OpenRC service `capz` uses only the instance-local K3s admin identity.
The management clock must have a valid UTC hardware clock, agree with it
within five minutes and be no older than the day before the build. This
checks plausibility. The host still needs a trustworthy clock.

1. From the protected console inspect `cat /var/lib/capz-install/status`
   and `tail -30 /var/lib/capz-install/events`. Each line includes UTC,
   seconds since boot and the stage. The same stage messages go to ttyS0.
   Allow 20 minutes for API startup, 10 minutes for DNS and 15 minutes per
   controller stage on slow guests. Advance only after the current boot
   has `/run/capz-ready`, the API is live and the seven-object server dry
   run succeeds. Do not grant access or register a platform beforehand.
   This is an operational gate for trusted administrators.
2. On a blocked stage retain the event record. Check the reported
   prerequisite, image cache, local certificate or webhook endpoints.
   A version conflict requires a reviewed upgrade or restoration, never
   force an update. After repair and once the original installer has exited,
   run `capz-install` as root. A stale lock after a forced stop can be cleared
   by a clean reboot. Existing resources are read first and the installer
   only attempts creates. It never applies an update. A reboot checks current
   state even when the previous persistent status was ready.
3. Confirm the `cert-manager/capz-probe` Certificate is Ready and run
   `k3s kubectl create --dry-run=server --validate=strict -f /opt/capz/validation.yaml -o name`.
   On a fresh cluster `k3s kubectl get zstackclusters,zstackmachines -A -o name`
   should stay empty. Reserve the synthetic demo names in the default
   namespace for this check. A successful restart appends a new ready
   event without any intervening create event.

## Isolated boot

1. Use two new QCOW2 overlays backed by the read-only artifact. For each
   use an x86_64 BIOS VM, four vCPUs, 6 GiB memory, VirtIO disk and one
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
