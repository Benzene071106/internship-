#!/usr/bin/env bash
# Install the next vLLM into a NEW environment and check it on the GPU for a few seconds. See docs/vllm_upgrade.md.
# ~/venvs/ops stays as it is: that is the way back.
#   bash security/vllm_upgrade.sh ~/venvs/vllm-0.35.0
set -euo pipefail
new=${1:?usage: vllm_upgrade.sh NEW_ENVIRONMENT_FOLDER}
cd "$(dirname "$0")/.."
export PIP_USER=0
stop() { echo "STOP: $*" >&2; exit 1; }
[[ ! -e $new ]] || stop "$new exists already"
ours='scripts/(after_j9|j9_after_fill|fill_cells|holiday)\.sh|holiday_slot\.sh|security/dgx_check\.sh|security_last\.sh|stress\.(security|scorecard)_gpu|b200[./]f1_clean_sweep'
! pgrep -f "$ours" > /dev/null || stop "one of our DGX jobs is running or waiting"
driver=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1) || stop "nvidia-smi does not answer"
echo "driver $driver"

python3 -m venv "$new"
"$new/bin/python" -m pip install -q --require-hashes --only-binary :all: -r requirements-vllm.lock

# This vLLM is built for CUDA 13, which needs driver 580. NVIDIA's compatibility libraries make it work on an older data center driver.
if (( ${driver%%.*} < 580 )); then
  file=cuda-compat-impl-580.95.05-h676940d_0.conda
  curl -fsSL "https://conda.anaconda.org/conda-forge/linux-64/$file" -o "$new/$file"
  echo "120f94125a4008102e5e8c747d1e21a3fe8b35a51c7a0f987c4fa1e3ce2dfffe  $new/$file" | sha256sum -c --quiet
  "$new/bin/python" - "$new" "$new/$file" <<'PY'
import sys, tarfile, zipfile, zstandard
folder, package = sys.argv[1:]
with zipfile.ZipFile(package) as outer:
    name = next(item for item in outer.namelist() if item.startswith("pkg-"))
    with outer.open(name) as packed, tarfile.open(fileobj=zstandard.ZstdDecompressor().stream_reader(packed), mode="r|") as inner:
        inner.extractall(folder, filter="data")
PY
  rm "$new/$file"
  # vLLM reads the first two. LD_LIBRARY_PATH is for everything else that uses the GPU in this environment.
  cat >> "$new/bin/activate" <<EOF
export VLLM_ENABLE_CUDA_COMPATIBILITY=1
export VLLM_CUDA_COMPATIBILITY_PATH="\$VIRTUAL_ENV/cuda-compat"
export LD_LIBRARY_PATH="\$VIRTUAL_ENV/cuda-compat\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
EOF
fi

source "$new/bin/activate"
python - <<'PY'
import torch, vllm
from vllm.benchmarks.datasets import RandomDataset
print("torch", torch.__version__, "CUDA", torch.version.cuda, "vLLM", vllm.__version__)
assert torch.cuda.is_available(), "PyTorch cannot use the GPU with this driver"
x = torch.ones(1000, 1000, device="cuda")
assert (x @ x)[0, 0].item() == 1000
print("GPU works:", torch.cuda.get_device_name(0))
PY
echo "INSTALLED. Next: source $new/bin/activate, then docs/vllm_upgrade.md step 3."
