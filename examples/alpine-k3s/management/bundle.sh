#!/bin/sh
# On Linux amd64 with Python 3.11+, PyYAML and strace:
#   bundle.sh [--candidate TRUSTED_LOCK] BASE_INPUTS UPSTREAM PROVIDER_RELEASE NEW_DIRECTORY
# BASE_INPUTS is prepare.py's offline cache. UPSTREAM has the version directories
# and oci/ files in materials.lock. PROVIDER_RELEASE is the approved tree for the selected version.
# Copy NEW_DIRECTORY to /opt/capz without modifying it. The K3s binary and base
# images already installed by sanitize.sh are checked separately by base.sha256.
# Verify SHA256SUMS against an independent trusted digest before bootstrapping.
# Install rendered/cert-manager.yaml first, then the four rendered providers.
# Never apply workload examples, grants or CNI to the management cluster.
set -eu
exec python3 -B "$(dirname "$0")/bundle.py" "$@"
