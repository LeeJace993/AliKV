#!/usr/bin/env bash
set -euo pipefail
role=$1
shift
export LD_LIBRARY_PATH="/home/Mooncake/outputs/lib:/usr/lib64/urma:${ALI_LIB_PREFIX:-}:${LD_LIBRARY_PATH:-}"
source /opt/alikv/urma.sh
export_urma_device
export_nof_urma_env
if [[ "$role" == master ]]; then
    exec "$@"
fi
export PATH="/usr/local/cuda/bin:$PATH"
if [[ "$MC_NOF_VSEGMENT" == 1 ]]; then
    unset MC_MEM_REPLICA_NUM MC_NOF_REPLICA_NUM
fi
python3 - <<'PY'
import json, os
from pathlib import Path
from mooncake.store import MooncakeDistributedStore
from kvcache_trace.force_tokens import ForcedSequenceLogitsProcessor
cfg = json.loads(Path("/opt/ali-template.json").read_text())
cfg["device_name"] = os.environ["URMA_DEVICE"]
text = json.dumps(cfg, indent=2)
Path(os.environ["MOONCAKE_CONFIG_PATH"]).write_text(text)
Path("/var/log/mooncake/mooncake-effective.json").write_text(text)
PY
exec "$@" --api-key "$VLLM_API_KEY"
