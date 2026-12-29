#!/usr/bin/env bash
set -euo pipefail
command -v vllm
command -v urma_admin
python3 -m pip install --no-index --no-deps --force-reinstall /opt/alikv-nof/mooncake_transfer_engine-*.whl
# Inspect installed files without importing CUDA or initializing the GPU in a build.
python3 - <<'PY'
from importlib.util import find_spec
from pathlib import Path
import mmap

def package(name):
    spec = find_spec(name)
    if spec is None or not spec.submodule_search_locations:
        raise SystemExit(f"Missing {name}. For kvcache_trace supply --trace-dir.")
    return Path(next(iter(spec.submodule_search_locations)))

def contains(path, marker):
    if not path.stat().st_size:
        return False
    with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        return m.find(marker) != -1

mc = package("mooncake")
if not any(contains(p, b"MC_NOF_QPAIRS_PER_SEGMENT") for p in mc.rglob("*.so*") if p.is_file()):
    raise SystemExit("Missing NoF SPDK marker in the installed Mooncake package. Check the wheel build.")
if not any(contains(p, b"ForcedSequenceLogitsProcessor") for p in package("kvcache_trace").rglob("*.py")):
    raise SystemExit("Missing ForcedSequenceLogitsProcessor")
if not any(contains(p, b"MooncakeStoreConnector") for p in (package("vllm") / "distributed").rglob("*.py")):
    raise SystemExit("Missing MooncakeStoreConnector")
PY
