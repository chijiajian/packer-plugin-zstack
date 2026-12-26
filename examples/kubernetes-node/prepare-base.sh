#!/bin/sh
# Runs only on the throwaway builder's writable overlay, after cloud-final.
set -eu
test "$(cat /sys/class/dmi/id/product_name)" = capz-builder
echo hardware >/dev/ttyS1
test "$(uname -m)" = x86_64
test ! -d /sys/firmware/efi
test -b /dev/vda
echo datasource >/dev/ttyS1
test "$(cloud-id)" = nocloud
test "$(uname -r)" = 6.8.0-155-generic
test "$(dpkg-query -W -f='${Version}' cloud-init)" = '26.2-0ubuntu1~24.04.3'
echo drivers >/dev/ttyS1
test -d /sys/module/virtio_net
test -d /sys/module/virtio_blk
echo timesync >/dev/ttyS1
systemctl is-enabled --quiet systemd-timesyncd.service
test ! -e /etc/cloud/cloud-init.disabled
# Do not pin a local seed or install a cluster init service in the template.
echo cleanup >/dev/ttyS1
sh /run/capz-sanitize.sh
