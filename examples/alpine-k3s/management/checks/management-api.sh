#!/bin/sh
# Root-only post-start health check. No credentials or command output in logs.
set -eu
[ "$#" -eq 1 ] || exit 2
case "$1" in ''|*[!0-9.]*) exit 2 ;; esac
# The generated admin kubeconfig carries the instance CA and client identity.
# Override only the server URL to validate the actual management-address SAN.
k3s kubectl --kubeconfig=/etc/rancher/k3s/k3s.yaml \
    --server="https://$1:6443" --request-timeout=5s get --raw=/readyz >/dev/null 2>&1 || exit 1
status=$(k3s secrets-encrypt status 2>/dev/null) || exit 1
printf '%s\n' "$status" | grep -Eq '^Encryption Status:[[:space:]]+Enabled[[:space:]]*$' || exit 1
