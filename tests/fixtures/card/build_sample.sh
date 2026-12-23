#!/usr/bin/env bash
# Rebuilds sample.so, the aarch64 module the metadata tests read. Needs zig (0.15.2 was used).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../../.." && pwd)"
"${ZIG:-zig}" cc -target aarch64-linux-gnu.2.25 -shared -fPIC -O2 -Wall -Wextra -Werror -s \
    -I "$root/native/card-loader" -o "$here/sample.so" "$here/sample_module.c"
