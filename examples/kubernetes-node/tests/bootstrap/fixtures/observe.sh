#!/bin/sh
# NoCloud vendor data installs an observer independent of the user data under test.
set -eu
test "$(cat /sys/class/dmi/id/product_name)" = offline-rehearsal
echo observe >/dev/ttyS1
cat >/etc/systemd/system/rehearse.service <<'UNIT'
[Unit]
Description=Disposable dual-role rehearsal
After=containerd.service
[Service]
ExecStart=/bin/sh /usr/local/sbin/rehearse
StandardOutput=null
StandardError=null
[Install]
WantedBy=multi-user.target
UNIT
install -m 0700 /dev/null /usr/local/sbin/rehearse
cat >/usr/local/sbin/rehearse <<'SCRIPT'
set -eu
test "$(cat /sys/class/dmi/id/product_name)" = offline-rehearsal
exec 3<>/dev/ttyS1
stty raw -echo <&3
echo service >&3
phase=observer
trap 'echo "failed $phase" >&3' EXIT
cloud-init status --wait >/dev/null
echo cloud >&3
node=$(hostname)
test "$node" = "$(cloud-init query v1.local_hostname)"
phase=network
link=$(ip -o link show | awk -F': ' '/52:54:00:21:82:/ {print $2}')
test -n "$link"
ip link set dev "$link" up
ip address replace @ADDRESS@/24 dev "$link"
ip route replace default via 10.82.0.254 dev "$link"
ip route show default | grep -Fq "via 10.82.0.254 dev $link"
echo runtime >&3
check-node-runtime
echo online >&3
export KUBECONFIG=/etc/kubernetes/admin.conf
version=$(jq -r .kubernetes /usr/local/share/node/lock.json)
fingerprint() { sha256sum | cut -d' ' -f1; }
identity() {
    touch /run/finished
    phase=kubeconfig
    test -s /etc/kubernetes/kubelet.conf
    phase=ca
    test -s /etc/kubernetes/pki/ca.crt
    phase=once
    test "$(wc -l </var/lib/role-attempts)" = 1
    phase=kubelet
    for _ in $(seq 1 60); do
        if systemctl is-active --quiet kubelet; then break; fi
        sleep 2
    done
    systemctl is-active --quiet kubelet
    echo "identity $node $(fingerprint </etc/machine-id) $(fingerprint </etc/kubernetes/pki/ca.crt) $(fingerprint </proc/sys/kernel/random/boot_id)" >&3
}
empty() {
    test ! -e /etc/kubernetes/admin.conf
    test ! -e /etc/kubernetes/kubelet.conf
    test ! -e /etc/kubernetes/manifests/kube-apiserver.yaml
    test ! -e /var/lib/etcd/member
    test ! -e /var/lib/kubelet/pki/kubelet-client-current.pem
}
admit() {
    # Do not put a bootstrap token in the process table or serial output.
    read -r token pin <&3
    umask 077
    cat >/run/join.yaml <<CONFIG
apiVersion: kubeadm.k8s.io/v1beta4
kind: JoinConfiguration
discovery:
  bootstrapToken:
    apiServerEndpoint: 10.82.0.1:6443
    token: $token
    caCertHashes: ["sha256:$pin"]
timeouts:
  discovery: 25s
  tlsBootstrap: 30s
CONFIG
    unset token
}
failure() {
    # Only known stage labels may leave the guest.
    for reason in preflight certs kubeconfig etcd control-plane kubelet-start wait-control-plane upload-config bootstrap-token addon discovery; do
        if grep -Fq "[$reason]" /run/result; then phase=$reason; fi
    done
    if grep -Eqi 'no default routes|default route.*not found' /run/result; then phase=route; fi
    if grep -Eqi 'failed to pull image' /run/result; then phase=image; fi
    if grep -Eqi 'unknown field|strict decoding error|invalid configuration' /run/result; then phase=config; fi
    exit 1
}
watch_bootstrap() {
    while test ! -e /run/finished; do
        sleep 20
        step=preflight
        for reason in certs kubeconfig etcd control-plane kubelet-start wait-control-plane upload-config bootstrap-token addon discovery; do
            if grep -Fq "[$reason]" /run/result; then step=$reason; fi
        done
        status=$(systemctl is-active kubelet || true)
        count=$(crictl ps -q | wc -l)
        test ! -e /run/finished || return 0
        echo "progress $step $status $count" >&3
        journalctl -u kubelet --no-pager -n 100 >/run/status
        for reason in 'failed to validate nodeIP' 'failed to run Kubelet' 'failed to pull image' 'Failed to create pod sandbox' 'no default routes' 'failed to create container' 'failed to create shim task' 'not a valid node IP'; do
            if grep -Fiq "$reason" /run/status; then echo "diagnostic $reason" >&3; fi
        done
    done
}
if test -e /run/role; then
    phase=input
    role=$(cat /run/role)
    case "$role" in
      init|join|expired|interrupt)
        empty
        echo "$role" >>/var/lib/role-attempts
        address=$(ip -4 -o addr show scope global | awk 'NR==1 {split($4,a,"/"); print a[1]}')
        printf 'KUBELET_EXTRA_ARGS=--node-ip=%s\n' "$address" >/etc/default/kubelet
        ;;
      *) empty; echo truncated >&3; role=invalid ;;
    esac
    phase=bootstrap
    case "$role" in init|join) watch_bootstrap & ;; esac
    case "$role" in
      init)
        test "$node" = cp
        echo init-start >&3
        kubeadm init --kubernetes-version="$version" --apiserver-advertise-address=10.82.0.1 \
            --pod-network-cidr=192.168.0.0/16 --token-ttl=2m --skip-token-print >/run/result 2>&1 || failure
        identity ;;
      join)
        test "$node" = worker
        admit
        kubeadm join --config=/run/join.yaml >/run/result 2>&1 || failure
        unlink /run/join.yaml
        identity ;;
      expired|interrupt)
        admit
        phase=api-access
        timeout 10 bash -c 'exec 4<>/dev/tcp/10.82.0.1/6443'
        phase=$role
        deadline=75
        if test "$role" = interrupt; then
            ip link set dev "$link" down
            deadline=8
        fi
        rc=0
        timeout "$deadline" kubeadm join --config=/run/join.yaml >/run/result 2>&1 || rc=$?
        unlink /run/join.yaml
        if test "$role" = interrupt; then
            test "$rc" = 124
            grep -Fq '[preflight]' /run/result
        else
            test "$rc" = 1
            grep -Eiq 'JWS signature|unauthorized|couldn.t validate the identity|token.*(invalid|expired)' /run/result
        fi
        empty
        echo "$role" >&3 ;;
    esac
elif test -e /var/lib/role-attempts; then
    phase=restart
    identity
else
    phase=absent
    empty
    echo absent >&3
fi
while read -r action <&3; do
    phase=$action
    case "$action" in
      ticket|short)
        test "$node" = cp
        ttl=4m
        if test "$action" = short; then ttl=8s; fi
        ticket=$(kubeadm token create --ttl "$ttl")
        id=${ticket%%.*}
        pin=$(openssl x509 -in /etc/kubernetes/pki/ca.crt -pubkey -noout |
            openssl pkey -pubin -outform der | fingerprint)
        if test "$action" = short; then
            expiry=$(kubectl get secret "bootstrap-token-$id" -n kube-system -o jsonpath='{.data.expiration}' | base64 -d)
            sleep 12
            test "$(date +%s)" -gt "$(date -d "$expiry" +%s)"
        fi
        echo "$ticket $pin" >&3
        unset ticket ;;
      revoke)
        kubectl delete secret "bootstrap-token-$id" -n kube-system --ignore-not-found
        echo revoked >&3 ;;
      members)
        for i in $(seq 1 60); do
            if kubectl --request-timeout=5s get --raw=/readyz >/dev/null &&
               kubectl --request-timeout=5s get nodes -o json >/run/nodes &&
               jq -e '([.items[].metadata.name]|sort)==["cp","worker"] and all(.items[]; .status.nodeInfo.machineID != null and .status.nodeInfo.bootID != null)' /run/nodes >/dev/null; then
                for n in cp worker; do
                    field() { jq -er --arg n "$n" ".items[] | select(.metadata.name == \$n) | $1" /run/nodes; }
                    echo "member $n $(field .status.nodeInfo.machineID | fingerprint) $(field .metadata.uid | fingerprint) $(field .status.nodeInfo.bootID | fingerprint)" >&3
                done
                break
            fi
            sleep 3
        done ;;
      reboot|poweroff)
        trap - EXIT
        systemctl --no-block "$action"
        exit 0 ;;
      *) exit 1 ;;
    esac
done
SCRIPT
systemctl daemon-reload
systemctl enable rehearse.service
systemctl start --no-block rehearse.service
