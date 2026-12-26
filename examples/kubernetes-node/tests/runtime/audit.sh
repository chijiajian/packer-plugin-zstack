#!/bin/sh
set -eu
test "$(cat /sys/class/dmi/id/product_name)" = capz-inspector
echo attach >/dev/ttyS1
disk=/dev/disk/by-id/virtio-base-part1
for i in $(seq 1 90); do
    test ! -b "$disk" || break
    sleep 1
done
test "$(blockdev --getro "$disk")" = 1
mkdir /run/view
mount -t ext4 -o ro,noload,nosuid,nodev,noexec "$disk" /run/view
python3 - >/dev/ttyS1 <<'PY'
import sys
sys.path.insert(0, '/run')
from audit import Path, check
error = check(Path('/run/view'))
if error:
    print('rejected base', error)
    sys.exit(1)
PY
umount /run/view
echo clean >/dev/ttyS1
