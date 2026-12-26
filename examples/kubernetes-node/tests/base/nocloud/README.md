# NoCloud clone isolation fixtures

Run `sh examples/kubernetes-node/tests/base/nocloud/check.sh` from the repository root.
The check compares the four files with the expected synthetic inputs. It never runs
guest commands. Neither seed grants access or initializes Kubernetes.

## Local acceptance

1. Record the digest of the cleaned, shut-down base. Use two fresh writable overlays
   backed by that same read-only image. Give each VM its own machine UUID and MAC.
   For each [NoCloud](https://docs.cloud-init.io/en/latest/reference/datasources/nocloud.html)
   seed, put the contents of **one** directory (`a` or `b`) at the root of a separate
   volume labeled `CIDATA`. Attach only the matching seed. Boot isolated x86_64
   guests with BIOS and VirtIO disk and network devices.
2. After cloud-init completes successfully, check that the hostnames are
   `node-demo-a` and `node-demo-b` and the detected instance IDs are `iid-demo-a`
   and `iid-demo-b`. Compare fingerprints of the nonempty machine IDs and generated
   SSH host public keys. Both guests must have distinct identities. Each guest's
   `/var/lib/node-demo-first-boot.log` must contain exactly one line, `first-boot`.
3. Reboot with the same overlay, hardware identity and seed per guest. Wait for
   cloud-init again. The hostname and identity fingerprints must remain stable
   within each guest and the marker must still occur exactly once. After shutdown,
   confirm the original base digest has not changed. Retain only sanitized results
   and remove the disposable overlays and seed volumes.

A missing marker, failed cloud-init run or absent identity is a failed check.
Use a fresh overlay without a seed for the separate missing-input case.
