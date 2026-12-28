#!/bin/sh
# Exercise the real orchestration with private files and deterministic probes.
# No kubeconfig, K3s, platform credentials or root filesystem modifications.
set -eu
m=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
mkdir run etc rendered cluster
sed -e 's|^cd /opt/capz|cd .|' -e 's|^\. /usr/local/sbin/capz-readiness|. ./probes|' \
    -e 's|state=/var/lib/capz-install|state=./state|' -e 's|/run/capz-|./run/capz-|g' \
    -e 's|/etc/capz|./etc/capz|g' -e 's|/dev/ttyS0|./no-device|g' \
    -e 's| + \$2 | + 0 |' "$m/install.sh" > install
sed -e 's|/etc/capz-|./etc/capz-|g' "$m/readiness.sh" > probes
cat >>probes <<'PROBES'
verify_materials() { [ -s etc/capz.sha256 ]; }
clock_ready() { [ "$fault" != clock ]; }
storage_ready() { [ "$fault" != storage ]; }
api_ready() { [ "$fault" != api ]; }
dns_ready() { [ "$fault" != dns ]; }
images_ready() { [ "$fault" != images ]; }
component_ready() { [ "$fault" != "$1" ]; }
k() {
    case "$*" in
        "get deployments -A "*) [ "$fault" != inventory ] && cat deployment ;;
        "get crds "*) cat definitions ;;
        "get -f "*) test -f "cluster/${3##*/}" ;;
        "create -f "*)
            echo "$3" >> writes
            touch "cluster/${3##*/}"
            ;;
        "-n cert-manager wait "*) [ "$fault" != certificate ] ;;
        "create --dry-run=server --validate=strict -f validation.yaml -o name") [ "$fault" != admission ] ;;
        "create --dry-run=server --validate=strict -f validation-zsvirt.yaml -o name") [ "$fault" != zsvirt ] ;;
        *) exit 2 ;;
    esac
}
PROBES
echo 'core Deployment capi-system capi-controller-manager release||controller:v1|Never' > etc/capz-plan
echo 'core CustomResourceDefinition - clusters.cluster.x-k8s.io release|||Namespaced|v1beta2:true:true,' >>etc/capz-plan
: > definitions
: > deployment
: > writes
reject() {
    if fault=$1 sh install; then echo "unexpected success $1"; exit 1; fi
    grep -q "blocked $2$" state/status
    [ ! -f run/capz-ready ] && [ "$(wc -l <writes)" -eq "$3" ]
}
reject none materials 0
echo version >etc/capz.sha256
for fault in clock storage api dns images inventory; do reject "$fault" "$fault" 0; done
for version in 'release||controller:v2|Never' 'other||controller:v1|Never'; do
    echo "Deploymentcapi-system/capi-controller-manager $version" >deployment
    reject none resource-version-review-upgrade 0
done
echo 'Deploymentcapi-system/capi-controller-manager release||controller:v1|Never' >deployment
echo 'CustomResourceDefinition-/clusters.cluster.x-k8s.io release|||Namespaced|v1beta1:true:true,' >definitions
reject none resource-version-review-upgrade 0
echo 'CustomResourceDefinition-/clusters.cluster.x-k8s.io release|||Namespaced|v1beta2:true:true,' >definitions
reject cert-manager cert-manager 1
reject certificate certificate 2
reject core core 3
reject bootstrap bootstrap 4
reject control-plane control-plane 5
reject infrastructure infrastructure 6
reject admission admission 6
touch validation-zsvirt.yaml
reject zsvirt admission 6
for n in 1 2; do
    fault=none sh install
    grep -q ' ready$' run/capz-ready
    [ "$(wc -l <writes)" -eq 6 ]
done
rm cluster/core.yaml
fault=none sh install
[ "$(wc -l <writes)" -eq 7 ]
echo changed >etc/capz.sha256
reject none version-review-upgrade 7
echo "Passed prerequisite, certificate, resume, admission, no-op, missing-stage and version fixtures"
# Exercise individual backend probes with no live service or privileged paths.
sed -e 's|/etc/capz-|./etc/capz-|g' -e 's|/sys/class/rtc/rtc0/since_epoch|./rtc|g' \
    "$m/readiness.sh" > live-probes
. ./live-probes
echo 1 >etc/capz-epoch
date -u +%s >rtc
clock_ready
echo 2 >rtc
if clock_ready; then exit 1; fi
cat >etc/capz-plan <<'PLAN'
core Endpoint capi-system webhook -
core ValidatingWebhookConfiguration - validator 2
PLAN
k() {
    case "$*" in
        *endpointslices*) echo "$endpoint" ;;
        *WebhookConfiguration*) printf '%s\n' "$ca" ;;
        *) exit 2 ;;
    esac
}
endpoint=false
ca=one
if component_ready core; then exit 1; fi
endpoint=true
if component_ready core; then exit 1; fi
ca='one
two'
component_ready core
echo "Passed RTC, endpoint and partial CA fixtures"
