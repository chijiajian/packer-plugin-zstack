# Ubuntu business node base

Build an identity-free intermediate disk on a local QEMU host. This stage
does not install Kubernetes or start a cluster. Packer uses its built-in
`null` builder to run the same isolated QEMU harness on ARM and x86 hosts.
No SSH login, network connection, cloud account or privileged mount is required.

## Inputs

Use [Noble amd64 release-20261213](https://cloud-images.ubuntu.com/releases/noble/release-20261213/)
and follow [Ubuntu's signature verification procedure](https://ubuntu.com/docs/public-images/public-images-how-to/verify-image-checksum/).
The signed `SHA256SUMS` was checked against Ubuntu key
`D2EB44626FDDC30B513D5BB71A5D6C4C7DB87C81`. Retain the verified release
metadata with the private build inputs.

| File | SHA-256 |
| --- | --- |
| ubuntu-24.04-server-cloudimg-amd64.img | `ce8aacfc51dca2628edf87901336f21d0443bb9961d8523e727f33d76c2c77e2` |
| ubuntu-24.04-server-cloudimg-amd64.manifest | `82a38544389d349ab92a53e25e731f7432eaf7d078a801102df825dca25f98d2` |

The host needs Packer (validated with 1.9.4), Python 3.10+, POSIX sh, cmp, xorriso,
qemu-img, qemu-system-x86_64 and SeaBIOS. Use an x86_64 Linux host with
access to /dev/kvm for hardware acceleration. QEMU falls back to TCG when KVM
is unavailable. Allow room for the 580 MiB source, disposable overlays, and the
compressed output. Each guest uses two virtual CPUs and 1 GiB RAM. TCG emulation
can take several minutes per guest. A disconnected VirtIO NIC is intentional.

## Run

From `examples/kubernetes-node`, first run the synthetic checks:

```sh
sh tests/base/nocloud/check.sh
python3 -B tests/base/test_contract.py
packer fmt -check base.pkr.hcl
```

Set `PKR_VAR_source_image` to the local verified QCOW2 file,
`PKR_VAR_output_directory` to a **new** directory outside this repository. Then run:

```sh
packer validate base.pkr.hcl
packer build base.pkr.hcl
```

The harness uses a disconnected VirtIO NIC, local seed media and disposable
write layers. It does not forward ports or share host directories with guests.
A source digest mismatch stops the build before the first boot. Never run the guest preparation or cleanup scripts on a
host. They are for a disposable guest only.

## Evidence and failure boundaries

* The builder boots a writable overlay on the signed source with legacy BIOS,
  VirtIO disk and NIC. It checks the actual kernel, cloud-init package,
  NoCloud and time service configuration. No external NTP sync is claimed.
  Identity cleanup runs once, after cloud-final and before shutdown.
* The flattened disk is read-only. One fresh clone receives empty user data
  and must not acquire cluster state. Two [NoCloud fixtures](nocloud/README.md)
  exercise different hardware and instance IDs. The reboot starts a writable
  child of the first guest's **shut-down** disk with the same hardware and seed.
  This preserves its first-boot state for a side-by-side check.
* A separate inspector starts from the signed source. Only after boot does it
  attach the sealed base and guest disks read-only, avoiding duplicate root
  labels. It reads the ext4 root on partition 1 without journal replay. A
  **separate writable overlay** receives a synthetic authorization marker and
  must fail inspection. A changed base digest, identical clone identities,
  identity drift, missing evidence or repeated boot marker prevents release.
* Only a successful run exports `node-base.qcow2` and `verification.txt` with the
  disk digest, per-guest accelerator and non-secret fingerprints. Keep these
  local. Temporary guest disks are removed when the harness exits. A failed
  build requires another new output directory. Preserve the last accepted disk until its replacement is verified.

These checks cover file-level contamination at known paths and synthetic log
markers. Use only the pinned clean source and synthetic inputs. This workflow
does not erase forensic remnants of a previously used disk, assess cloud
metadata isolation or validate the later runtime and CNI bundle.
