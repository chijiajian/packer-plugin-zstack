#!/bin/sh
# OpenRC background process. Re-enter after repairing a failed prerequisite.
set -eu
umask 077
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
unset KUBECONFIG
cd /opt/capz
. /usr/local/sbin/capz-readiness

state=/var/lib/capz-install
mkdir -p "$state"
mkdir /run/capz-install.lock || exit 1
trap 'rmdir /run/capz-install.lock' EXIT
trap 'exit 1' HUP INT TERM
rm -f /run/capz-ready

record() {
    message="$(date -u +%Y-%m-%dT%H:%M:%SZ) $(cut -d. -f1 /proc/uptime) $*"
    printf '%s\n' "$message" >> "$state/events"
    printf '%s\n' "$message" > "$state/status.new"
    mv "$state/status.new" "$state/status"
    if [ -c /dev/ttyS0 ]; then printf 'capz %s\n' "$message" >/dev/ttyS0 || :; fi
}

fail() {
    record "blocked $*"
    exit 1
}

# Monotonic deadlines also work before the guest wall clock has been verified.
await() {
    label=$1
    deadline=$(( $(cut -d. -f1 /proc/uptime) + $2 ))
    shift 2
    until "$@"; do
        [ "$(cut -d. -f1 /proc/uptime)" -lt "$deadline" ] || fail "$label"
        sleep 5
    done
    record "ok $label"
}

ensure_objects() {
    # Create-only, never upgrade or force ownership of live resources. A
    # partially completed create can return AlreadyExists for earlier entries.
    if ! k get -f "$1" -o name >/dev/null; then
        record "create $2"
        k create -f "$1" >/dev/null || k get -f "$1" -o name >/dev/null || return 1
    fi
}

install() {
    record start
    verify_materials || fail materials
    if [ -e "$state/version" ]; then
        cmp -s "$state/version" /etc/capz.sha256 || fail version-review-upgrade
    fi
    await clock 600 clock_ready
    await storage 300 storage_ready
    await api 1200 api_ready
    await dns 600 dns_ready
    await inventory 300 check_versions
    cp /etc/capz.sha256 "$state/version.new"
    mv "$state/version.new" "$state/version"
    await images 600 images_ready
    for stage in cert-manager core bootstrap control-plane infrastructure; do
        await "$stage-objects" 300 ensure_objects "/etc/capz-stages/$stage.yaml" "$stage"
        await "$stage" 900 component_ready "$stage"
        if [ "$stage" = cert-manager ]; then
            await certificate 600 certificate_ready
        fi
    done
    await admission 600 admission_ready
    await inventory 300 check_versions
    record ready
    cp "$state/status" /run/capz-ready
}

install
