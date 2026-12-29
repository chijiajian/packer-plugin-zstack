#!/bin/sh
# Isolated disposable clone only. Mutations below never run on the candidate.
set -eu
test "$(cat /sys/class/dmi/id/product_name)" = capz-builder
test "$(cloud-init query v1.instance_id)" = iid-capz-runtime-test
phase=inventory
trap 'echo "rejected cold $phase" >/dev/ttyS1' EXIT
lock=/usr/local/share/node/lock.json
test ! -e /etc/kubernetes/admin.conf
test ! -e /var/lib/kubelet/config.yaml
jq -r '.materials | to_entries[] | select(.key | endswith(".deb")) |
    [(.key | rtrimstr(".deb")), .value.version] | @tsv' "$lock" |
while read -r package version; do
    test "$(dpkg-query -W -f='${Status} ${Architecture} ${Version}' "$package")" = "install ok installed amd64 $version"
done
check-node-runtime
echo cri >/dev/ttyS1
phase=sandbox
cat >/run/sandbox.json <<'CONFIG'
{"metadata":{"name":"offline","namespace":"test","uid":"offline-1","attempt":1},
 "log_directory":"/run","linux":{"cgroup_parent":"system.slice","security_context":{"namespace_options":{"network":2}}}}
CONFIG
pod=$(crictl runp /run/sandbox.json)
crictl inspectp "$pod" | jq -e '.status.state == "SANDBOX_READY"' >/dev/null
crictl stopp "$pod"
crictl rmp "$pod"
echo sandbox >/dev/ttyS1
phase=probe
probe=$(jq -r .probe "$lock")
ctr -n k8s.io run --rm --read-only --user 65532:65532 "$probe" check-probe \
    /bin/sh -ec 'test "$(id -u)" = 65532; busybox --list | grep -qx httpd; busybox --list | grep -qx wget'
echo probe >/dev/ttyS1
expect_rejection() {
    if check-node-runtime 2>/run/diagnostic; then exit 1; fi
    grep -Fq "$1" /run/diagnostic
}
phase=wrong-digest
pause=$(jq -r .sandbox "$lock")
backup=example.invalid/test/original-probe:1
ctr -n k8s.io images tag --local "$probe" "$backup"
ctr -n k8s.io images tag --local --force "$pause" "$probe"
expect_rejection "incorrect CRI digest: $probe"
# Restore the reference before testing missing CNI and namespace isolation.
ctr -n k8s.io images tag --local --force "$backup" "$probe"
check-node-runtime
phase=missing-cni
cni=$(jq -r '.images[].name | select(contains("/third-party-cni-plugins:"))' "$lock")
ctr -n k8s.io images export /run/cni.tar "$cni"
ctr -n k8s.io images rm "$cni"
expect_rejection "missing CRI tag: $cni"
phase=wrong-namespace
ctr -n default images import --local /run/cni.tar
ctr -n default images ls -q | grep -Fxq "$cni"
expect_rejection "missing CRI tag: $cni"
trap - EXIT
echo negatives >/dev/ttyS1
