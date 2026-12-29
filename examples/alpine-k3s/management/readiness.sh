#!/bin/sh
# Functions sourced by capz-install. Inputs are the read-only release and
# instance-local K3s configuration. API bodies and credentials stay off logs.
k() {
    k3s kubectl --kubeconfig=/etc/rancher/k3s/k3s.yaml --request-timeout=30s "$@" 2>/dev/null
}

verify_materials() {
    sha256sum -cs /etc/capz.sha256 && sha256sum -cs SHA256SUMS &&
        sha256sum -cs base.sha256 && sha256sum -cs /etc/capz-plan.sha256
}

clock_ready() {
    # Offline guests use the hypervisor RTC. Reject an uninitialized clock.
    rtc=$(cat /sys/class/rtc/rtc0/since_epoch) || return 1
    now=$(date -u +%s)
    [ "$now" -ge "$(cat /etc/capz-epoch)" ] && [ "$(date -u +%Y)" -lt 2100 ] &&
        [ "$((now-rtc))" -le 300 ] && [ "$((rtc-now))" -le 300 ]
}

storage_ready() {
    [ -d /var/lib/rancher/k3s/server/db ] &&
        [ -w /var/lib/rancher/k3s/server/db ] &&
        [ "$(df -Pk /var/lib/rancher/k3s | awk 'END{print $4}')" -ge 1048576 ]
}

api_ready() {
    address=$(ip -o -4 addr show dev eth0 scope global | awk '{split($4,a,"/"); print a[1]}')
    management-api "$address" && k get --raw=/version | grep -Fq 'v1.37.4+k3s1'
}

dns_ready() {
    address=$(k -n kube-system get service kube-dns -o jsonpath='{.spec.clusterIP}') || return 1
    [ -n "$address" ] && timeout 10 nslookup kubernetes.default.svc.cluster.local "$address" >/dev/null 2>&1
}

check_versions() {
    # Read errors are retryable. A confirmed version conflict stops all writes.
    common='{.metadata.annotations.capz\.zstack\.io/bundle}{"|"}{.metadata.labels.app\.kubernetes\.io/version}{"|"}'
    deploy='{range .items[*]}Deployment{""}{.metadata.namespace}{"/"}{.metadata.name}{" "}'
    deploy="$deploy$common"'{.spec.template.spec.containers[*].image}{"|"}{.spec.template.spec.containers[*].imagePullPolicy}{"\n"}{end}'
    crd='{range .items[*]}CustomResourceDefinition-/{.metadata.name}{" "}'
    crd="$crd$common"'{.metadata.labels.cluster\.x-k8s\.io/v1beta2}{"|"}{.spec.scope}{"|"}'
    crd="$crd"'{range .spec.versions[*]}{.name}{":"}{.served}{":"}{.storage}{","}{end}{"\n"}{end}'
    deployments=$(k get deployments -A -o "jsonpath=$deploy") || return 1
    definitions=$(k get crds -o "jsonpath=$crd") || return 1
    printf '%s\n%s\n' "$deployments" "$definitions" | awk '
        NR==FNR {if ($2=="Deployment" || $2=="CustomResourceDefinition") expected[$2 $3 "/" $4]=$5; next}
        ($1 in expected) && (NF!=2 || $2!=expected[$1]) {exit 1}
    ' /etc/capz-plan - || fail resource-version-review-upgrade
}

images_ready() {
    for archive in upstream.oci.tar zstack/manager.oci.tar; do
        case $archive in upstream*) group=upstream ;; *) group=zstack ;; esac
        cached=$(k3s ctr images list -q 2>/dev/null) || return 1
        if ! printf '%s\n' "$cached" | awk -v group="$group" '
            NR==FNR {if ($1==group) missing[$2]=1; next} {delete missing[$1]}
            END {exit (length(missing)>0)}
        ' images.tsv -; then
            timeout 300 k3s ctr images import "$archive" >/dev/null 2>&1 || return 1
        fi
    done
    # The CRI ID is the digest of the image configuration, not its tag.
    while read -r group reference manifest config; do
        info=$(k3s crictl inspecti "$reference" 2>/dev/null) || return 1
        printf '%s\n' "$info" | grep -Eq '"id":[[:space:]]*"'"$config"'"' || return 1
    done < images.tsv
}

component_ready() {
    while read -r part kind ns name image; do
        [ "$part" = "$1" ] || continue
        case $kind in
            Deployment)
                k -n "$ns" rollout status "deployment/$name" --timeout=10s >/dev/null || return 1
                ;;
            CustomResourceDefinition)
                k wait --for=condition=Established "crd/$name" --timeout=10s >/dev/null || return 1
                ;;
            Certificate)
                k -n "$ns" wait --for=condition=Ready "certificate/$name" --timeout=10s >/dev/null || return 1
                ;;
            Endpoint)
                k -n "$ns" get endpointslices -l "kubernetes.io/service-name=$name" \
                    -o 'jsonpath={.items[*].endpoints[*].conditions.ready}' | grep -qw true || return 1
                ;;
            *WebhookConfiguration)
                ca=$(k get "$kind" "$name" -o 'jsonpath={range .webhooks[*]}{.clientConfig.caBundle}{"\n"}{end}') || return 1
                [ -n "$ca" ] && [ "$(printf '%s\n' "$ca" | grep -c .)" -eq "$image" ] || return 1
                ;;
        esac
    done </etc/capz-plan
}

certificate_ready() {
    ensure_objects /etc/capz-probe.yaml certificate &&
        k -n cert-manager wait --for=condition=Ready certificate/capz-probe --timeout=10s >/dev/null
}

admission_ready() {
    k create --dry-run=server --validate=strict -f validation.yaml -o name >/dev/null || return 1
    if [ -f validation-zsvirt.yaml ]; then
        k create --dry-run=server --validate=strict -f validation-zsvirt.yaml -o name >/dev/null || return 1
    fi
}
