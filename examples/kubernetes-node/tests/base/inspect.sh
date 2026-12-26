#!/bin/sh
# A fresh Ubuntu VM receives disks only after boot to avoid duplicate root labels.
set -eu
test "$(cat /sys/class/dmi/id/product_name)" = capz-inspector
echo attach > /dev/ttyS1
mkdir /run/view
for item in base empty a b reboot dirty; do
    disk="/dev/disk/by-id/virtio-$item-part1"
    for i in $(seq 1 90); do
        test ! -b "$disk" || break
        sleep 1
    done
    if [ "$item" = dirty ]; then
        # Only this disposable overlay is writable.
        test "$(blockdev --getro "$disk")" = 0
        mount -t ext4 "$disk" /run/view
        mkdir -p /run/view/root/.ssh
        echo CAPZ_TEST_CREDENTIAL > /run/view/root/.ssh/authorized_keys
        umount /run/view
    else
        test "$(blockdev --getro "$disk")" = 1
    fi
    mount -t ext4 -o ro,noload,nosuid,nodev,noexec "$disk" /run/view
    python3 - "$item" >/dev/ttyS1 <<'PY'
import sys
sys.path.insert(0, '/run')
from audit import Path, check, identity
item = sys.argv[1]
root = Path('/run/view')
error = check(root, clean=item in ('base', 'dirty'))
if error != ('login-key' if item == 'dirty' else None):
    print('rejected', item, error)
    sys.exit(1)
if item in ('a', 'b', 'reboot'):
    print(item, *identity(root, 'a' if item == 'reboot' else item))
else:
    print(item, 'ok')
PY
    umount /run/view
done
