#!/usr/bin/env bash
set -euo pipefail
dst=/opt/transfer
mkdir -p "$dst/lib" "$dst/trace"
shopt -s nullglob
wheels=(/opt/extra/mooncake_transfer_engine-*.whl)
if (( ${#wheels[@]} == 0 )); then
    wheels=(/home/Mooncake/outputs/dist/mooncake_transfer_engine-*.whl)
fi
if (( ${#wheels[@]} != 1 )); then
    echo "Expected one NoF wheel in runtime outputs/dist. Supply a matching cp311 aarch64 wheel via --wheel." >&2
    exit 1
fi
cp -L "${wheels[0]}" "$dst/"
for lib in libfuse3.so.3 librdmacm.so.1 libaio.so.1 libbsd.so.0; do
    if [[ -f "/usr/lib64/$lib" ]]; then cp -L "/usr/lib64/$lib" "$dst/lib/"; fi
done
if [[ -d /opt/extra/kvcache_trace ]]; then cp -R /opt/extra/kvcache_trace "$dst/trace/"; fi
