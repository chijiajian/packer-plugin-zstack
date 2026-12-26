#!/bin/sh
# Exact fixtures only. Never execute user-data, even when it fails validation.
set -eu
cd "$(dirname "$0")"

for name in a b; do
    if ! cmp -s "$name/meta-data" - <<END
instance-id: iid-demo-$name
local-hostname: node-demo-$name
END
    then
        echo "$name/meta-data: unexpected instance ID, hostname or extra data" >&2
        exit 1
    fi
    if ! cmp -s "$name/user-data" - <<'END'
#cloud-config
preserve_hostname: false
runcmd:
  - 'echo first-boot >> /var/lib/node-demo-first-boot.log'
END
    then
        echo "$name/user-data: expected only the hostname policy and boot marker" >&2
        exit 1
    fi
done
echo 'Static NoCloud fixture check passed. No guests were booted.'
