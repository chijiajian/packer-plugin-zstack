#!/bin/sh
# Only the dedicated QEMU builder may erase its own disposable identity.
set -eu
test "$(cat /sys/class/dmi/id/product_name)" = capz-builder
test "$(cloud-init query v1.instance_id)" = iid-capz-builder
cloud-init clean --logs --machine-id --seed --configs network
# Keep only empty authorization files, and no generated host keys.
find /root /home -name authorized_keys -type f -exec truncate -s 0 {} +
find /etc/ssh -maxdepth 1 -name 'ssh_host_*' -type f -delete
find /var/lib/cloud -mindepth 1 -delete
find /var/lib/systemd -maxdepth 1 -name random-seed -type f -delete
if [ ! -L /var/lib/dbus/machine-id ]; then
    truncate -s 0 /var/lib/dbus/machine-id
fi
# Avoid carrying the builder's name and hardware-specific network config.
printf 'localhost\n' > /etc/hostname
find /var/log -type f -exec truncate -s 0 {} +
sync
