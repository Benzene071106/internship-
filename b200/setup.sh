# One-time setup on the B200 (no root). Pins vLLM 0.11.1 built for CUDA 12.8 (lab driver 570).
set -x
python3 -m venv ~/venvs/ops || { pip install --user virtualenv && python3 -m virtualenv ~/venvs/ops; }
source ~/venvs/ops/bin/activate; export PIP_USER=0
pip install -U pip
pip install "vllm==0.11.1" aiohttp psutil nvidia-ml-py uvloop huggingface_hub --extra-index-url https://download.pytorch.org/whl/cu128
python -c "import torch,vllm;print('CHECK torch',torch.__version__,'cuda',torch.version.cuda,'gpu_ok',torch.cuda.is_available(),'vllm',vllm.__version__)"
echo SETUP_DONE
