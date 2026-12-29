#!/bin/sh
# Run on the build host against an offline, read-only Alpine root filesystem.
# Usage: identity.sh ROOT < CANARY_FILE
# Feed one synthetic credential marker (16-512 bytes, optional final LF).
# Never supply a real secret. Only the extracted filesystem is inspected:
# compressed layers need separate checks. Platform data is detected via the canary.
# Exit 0 = no findings, 1 = contaminated, 2 = bad input or incomplete scan.
set -eu
exec python3 -I -B - "$@" 3<&0 <<'PY'
import os
import stat
import sys
from pathlib import Path


def reject(reason, status=1):
    # Neither path names nor file contents belong in the build log.
    print("identity check: " + reason, file=sys.stderr)
    raise SystemExit(status)


def check_path(path, mode, size):
    name = path.name
    key = path.as_posix()
    if name in ("authorized_keys", "authorized_keys2") or name.startswith("ssh_host_"):
        reject("SSH identity")
    if key in ("etc/machine-id", "var/lib/dbus/machine-id"):
        if not stat.S_ISREG(mode) or size:
            reject("machine identity")
    if name == "kubeconfig" or name.endswith(".kubeconfig") or path.parts[-2:] == (".kube", "config"):
        reject("kubeconfig")
    if key == "etc/rancher/k3s/k3s.yaml":
        reject("K3s admin credentials")
    # Preserve preloaded tarballs under agent/images. Never seal an initialized server.
    if key in (
        "var/lib/zstack-management",
        "var/lib/rancher/k3s/server",
        "var/lib/rancher/k3s/agent/client-kubelet.crt",
        "var/lib/rancher/k3s/agent/client-kubelet.key",
        "etc/rancher/node/password",
    ):
        reject("K3s runtime identity")
    if stat.S_ISLNK(mode) and key in (
        "var", "var/lib", "var/lib/rancher", "var/lib/rancher/k3s",
        "etc/rancher", "etc/rancher/k3s", "etc/ssh", "root", "home",
    ):
        reject("unverifiable identity directory", 2)


def check_bytes(path, marker):
    tail = b""
    with path.open("rb") as data:
        while True:
            chunk = data.read(1024 * 1024)
            if not chunk:
                break
            block = tail + chunk
            if marker in block:
                reject("credential marker")
            tail = block[-(len(marker) - 1):]


def scan(root, marker):
    if root == Path("/") or not root.is_dir():
        reject("expected an offline root", 2)
    release = root / "etc/alpine-release"
    if (root / "etc").is_symlink() or release.is_symlink() or not release.is_file():
        reject("missing Alpine release record", 2)

    def unreadable(_):
        reject("unreadable directory", 2)

    for folder, dirs, files in os.walk(root, followlinks=False, onerror=unreadable):
        for name in dirs + files:
            path = Path(folder) / name
            entry = path.lstat()
            check_path(path.relative_to(root), entry.st_mode, entry.st_size)
            if stat.S_ISREG(entry.st_mode):
                check_bytes(path, marker)


if len(sys.argv) != 2:
    reject("supply an offline root and a marker on stdin", 2)
try:
    with os.fdopen(3, "rb") as stream:
        marker = stream.read(514)
    if marker.endswith(b"\n"):
        marker = marker[:-1]
    if not 16 <= len(marker) <= 512 or b"\n" in marker or b"\r" in marker:
        reject("invalid marker", 2)
    scan(Path(sys.argv[1]).resolve(strict=True), marker)
except (OSError, RuntimeError):
    reject("incomplete filesystem scan", 2)
print("identity check: no known identity paths or marker found")
PY
