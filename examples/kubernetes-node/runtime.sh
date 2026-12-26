#!/bin/sh
# Runs from NoCloud on the writable build overlay only.
set -eu
test "$(cat /sys/class/dmi/id/product_name)" = capz-builder
test "$(cloud-init query v1.instance_id)" = iid-capz-builder
phase=media
trap 'echo "rejected runtime $phase" >/dev/ttyS1' EXIT
mkdir /run/media
mount -t iso9660 -o ro,nodev,nosuid,noexec /dev/sr0 /run/media
cd /run/media/materials
sha256sum --quiet -c SHA256SUMS
test "$(df --output=avail -k / | tail -1)" -gt 6291456
phase=kernel
printf 'overlay\nbr_netfilter\nvxlan\n' >/etc/modules-load.d/kubernetes.conf
while read -r module; do modprobe "$module"; done </etc/modules-load.d/kubernetes.conf
cat >/etc/sysctl.d/99-kubernetes.conf <<'SYSCTL'
net.ipv4.ip_forward = 1
net.bridge.bridge-nf-call-iptables = 1
SYSCTL
sysctl -p /etc/sysctl.d/99-kubernetes.conf
test "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs
test -z "$(swapon --noheadings)"
phase=packages
mkdir -p /etc/systemd/system/kubelet.service.d
printf '[Unit]\nConditionPathExists=/var/lib/kubelet/config.yaml\n' >/etc/systemd/system/kubelet.service.d/20-bootstrap.conf
DEBIAN_FRONTEND=noninteractive dpkg -i ./*.deb
systemctl stop containerd
mkdir -p /etc/containerd /usr/local/share/node
install -m 0644 lock.json /usr/local/share/node/lock.json
install -m 0755 /run/media/check-runtime.sh /usr/local/bin/check-node-runtime
phase=configure
cat >/etc/containerd/config.toml <<CONFIG
version = 3
[plugins.'io.containerd.cri.v1.images'.pinned_images]
  sandbox = '$(jq -r .sandbox lock.json)'
[plugins.'io.containerd.cri.v1.runtime'.containerd.runtimes.runc]
  runtime_type = 'io.containerd.runc.v2'
[plugins.'io.containerd.cri.v1.runtime'.containerd.runtimes.runc.options]
  SystemdCgroup = true
CONFIG
cat >/etc/crictl.yaml <<'CONFIG'
runtime-endpoint: unix:///run/containerd/containerd.sock
image-endpoint: unix:///run/containerd/containerd.sock
timeout: 20
CONFIG
systemctl daemon-reload
systemctl enable containerd kubelet
systemctl start containerd
phase=import
ctr -n k8s.io images import --local --digests --platform linux/amd64 images.tar
phase=inventory
check-node-runtime
phase=cleanup
systemctl stop containerd
# Remove only the empty kubelet package markers before the strict base audit.
for marker in /etc/kubernetes/manifests/.kubelet-keep /var/lib/kubelet/.kubelet-keep; do
    test -f "$marker" && test ! -L "$marker" && test ! -s "$marker" || exit 1
    unlink "$marker"
done
rmdir /etc/kubernetes/manifests
cd /
umount /run/media
sh /run/capz-sanitize.sh
trap - EXIT
echo installed >/dev/ttyS1
