#!/bin/sh
# Read-only health check, usable before the CNI has been deployed.
set -eu
lock=/usr/local/share/node/lock.json
version=$(jq -r .kubernetes "$lock")
test "$(kubeadm version -o short)" = "$version"
test "$(kubelet --version)" = "Kubernetes $version"
test "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs
test "$(sysctl -n net.ipv4.ip_forward)" = 1
test "$(sysctl -n net.bridge.bridge-nf-call-iptables)" = 1
test -d /sys/module/vxlan
test -x /opt/cni/bin/loopback
test "$(kubeadm config images list --kubernetes-version="$version" | LC_ALL=C sort)" = "$(jq -r '.kubeadmImages[]' "$lock" | LC_ALL=C sort)"
containerd config dump | grep -Fq "sandbox = '$(jq -r .sandbox "$lock")'"
containerd config dump | grep -Fq 'SystemdCgroup = true'
crictl info | jq -e 'any(.status.conditions[]; .type == "RuntimeReady" and .status == true)' >/dev/null
# The CRI ID is a config digest. Check tag-to-manifest mapping separately.
crictl images -o json | jq -e --slurpfile lock "$lock" '
  .images as $seen |
  $lock[0].images[] as $want |
  [$seen[] | select((.repoTags // []) | index($want.name) != null)] as $matches |
  if ($matches | length) == 0 then error("missing CRI tag: " + $want.name)
  elif any($matches[]; .id != $want.config) then error("incorrect CRI digest: " + $want.name)
  else true end' >/dev/null
listing=$(ctr -n k8s.io images ls)
jq -r '.images[] | [.name,.manifest] | @tsv' "$lock" |
while read -r name digest; do
    actual=$(printf '%s\n' "$listing" | awk -v ref="$name" '$1 == ref {print $3}')
    if [ "$actual" != "$digest" ]; then
        echo "missing or incorrect k8s.io manifest: $name" >&2
        exit 1
    fi
done
printf 'Verified %s and %s pinned CRI images\n' "$version" "$(jq '.images | length' "$lock")"
