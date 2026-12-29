#!/bin/sh
# No fetching during assembly. Supply a separately populated content store.
set -eu
umask 077
exec python3 -B "$(dirname "$0")/tests/runtime/build_runtime.py" \
    "${NODE_BASE:?}" "${NODE_SHA256:?}" "${NODE_MATERIALS:?}" "${NODE_OUTPUT:?}"
