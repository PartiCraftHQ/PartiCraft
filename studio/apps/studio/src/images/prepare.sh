#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
# Requires Node and sharp 0.34.5 (can be installed outside the tree via NODE_PATH).
exec node prepare.cjs
