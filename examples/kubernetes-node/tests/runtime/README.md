# Offline Kubernetes node runtime

Start with a sealed [Ubuntu base](../base/README.md) and its independently
recorded SHA-256. Use the same build host tools plus dpkg-deb. Allow space
for a 20 GiB sparse disk, the media, disposable overlays and compressed output.
Run from `examples/kubernetes-node` with private absolute paths outside Git.

## Prepare the store

Review [lock.json](lock.json) before fetching. The optional connected step
uses curl and public HTTPS endpoints. Preserve verified packages and OCI
objects because package pools can rotate. On restricted networks, transfer
the same store from a connected machine or populate it from a cache verified
against the upstream lock. Never re-resolve tags from a cache.

```sh
export PKR_VAR_materials=/path/to/private/store
python3 -B tests/runtime/fetch.py "$PKR_VAR_materials"
```

* `files/` contains the named amd64 packages and the upstream Calico manifest.
  For a lock update, check Ubuntu's signed indexes and the Kubernetes
  [stable v1.37 repository](https://pkgs.k8s.io/core:/stable:/v1.37/deb/).
  The signing key used for this Kubernetes Release was
  `DE15B14486CD377B9E876E1A234654DA9A296436`. Verify the signed Packages
  checksum, package checksums and extracted kubeadm, kubelet and kubectl
  binaries against `https://dl.k8s.io/release/v1.37.4/bin/linux/amd64/<name>.sha256`.
* `blobs/sha256/<hex>` contains each linux/amd64 manifest, config and layer.
  Generate names with `kubeadm config images list --kubernetes-version=v1.37.4`,
  enumerate all images in the pinned Calico YAML and add the probe.
  `python3 -B tests/runtime/resolve.py <image:tag> ...` prints upstream
  child-manifest and config digests for review. Recheck the deployment YAML
  for init containers, hooks and additional dependencies on each upgrade.

## Build and verify without network

```sh
export PKR_VAR_base_image=/path/to/base/node-base.qcow2
export PKR_VAR_base_sha256='<trusted 64 lowercase hex digits>'
export PKR_VAR_output_directory=/path/to/new/output
export CHECKPOINT_DISABLE=1
python3 -B tests/runtime/test_materials.py
packer fmt -check runtime.pkr.hcl
packer validate runtime.pkr.hcl
packer build runtime.pkr.hcl
```

The output directory must be new. The build checks the base hash, grows an
overlay, installs from local media and writes a standalone candidate. It
boots a disposable clone without package or image media, then audits the
candidate read-only. Collect `node-runtime.qcow2`, `inventory.json` and
`verification.json` together only after success. Compare normalized
inventories across runs. Record compressed bytes, virtual capacity and
disk digest for each individual run.

Inside a booted node, run `sudo check-node-runtime` to verify the kernel,
kubeadm and kubelet versions, containerd settings, CRI readiness, tag-to-config
IDs and k8s.io manifest digests. Inspect with `sudo crictl info` and
`sudo crictl images` via `unix:///run/containerd/containerd.sock`. Kubelet
waits for its bootstrap config. NetworkReady can remain false until CNI is
deployed. The offline test checks each installed package version, creates a
host-network sandbox and checks that
an unprivileged BusyBox process has both httpd and wget. It also rejects
a wrong digest, a missing CNI initializer and a copy only in another namespace.

The Calico manifest is inventory input only. Apply the intended IPv4 VXLAN
configuration after API bootstrap and verify the underlay MTU before choosing
the Pod MTU (1500/1450 is an assumption). Use the locked BusyBox probe as UID
65532 with `httpd -f -p 8080 -h /www` on a populated read-only volume and
`wget -qO- -T 5 http://<endpoint>:8080/` on a separate node. Cluster
initialization, joining and cross-node traffic require separate validation.
