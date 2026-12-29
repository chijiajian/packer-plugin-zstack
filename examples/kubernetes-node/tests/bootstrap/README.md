# Rehearse both roles from one offline candidate

Use an isolated x86_64 Linux KVM host with the [base prerequisites](../base/README.md),
QEMU with Unix stream networking (tested with 8.2), four vCPUs, about 5 GiB
available RAM and a private scratch volume for disposable QCOW2 overlays. No
cloud account, SSH login, bridge, port forwarding or additional image store
is used. Static routes point at an unassigned address on the isolated
Unix stream. Treat a candidate as executable guest software. Compare the runtime
digest and inventory against the trusted [runtime build](../runtime/README.md)
before starting.

From `examples/kubernetes-node`, choose a local scratch directory and a **new**
report path outside the checkout and outside the temporary guest directory.

```sh
export TMPDIR=/path/to/private/scratch
sh tests/bootstrap/verify.sh /path/to/runtime-output /path/to/new-report.json
```

The observer in NoCloud vendor data starts after cloud-init. User data selects
the role on first boot. A private serial channel carries one fresh short-lived
join ticket and the CA public-key pin to a single guest. Only the guest writes
the ticket into a temporary file under /run. Never capture the serial channel.
The API must return exactly the two expected nodes. Compare node UIDs,
machine IDs and CA fingerprints across a real reboot. Boot IDs must change
and match the API. CNI has not been deployed, so registration here cannot
establish Pod networking, scheduling readiness or real CAPI delivery.

Fresh clones cover empty and truncated role input, an expired ticket and an
interrupted join. The interrupted guest disables only its own virtual NIC.
Each failure must leave no admin credentials, API server manifest, etcd member
or joined kubelet identity, and no unexpected API node may remain.

Collect the JSON report only. Require a zero exit plus `passed`, `unchanged`
and `clean`. Failures retain their first stage. Shutdown and failure unwinding
stop only the QEMU processes owned by this invocation, then remove their private
`rehearsal-*` directory including overlays and seeds. If the host loses power
or the runner is forcibly killed, quarantine the run, verify the matching
processes have stopped and remove only that run's private directory. A missing
or partial report always fails validation.
