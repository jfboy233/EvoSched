"""Run inside a compatible PyTorch container, not on the control plane."""

import json
import subprocess
from pathlib import Path

import torch

assert torch.cuda.is_available(), "No CUDA GPU is accessible"
assert torch.cuda.device_count() == 1, "Expected exactly one assigned GPU"
inputs = list(Path("/inputs").glob("*/input.txt"))
text = inputs[0].read_text(encoding="utf-8") if inputs else ""
t = torch.ones((32, 32), device="cuda")
value = (t @ t).sum().item()
gpu_uuids = (
    subprocess.check_output(["nvidia-smi", "--query-gpu=uuid", "--format=csv,noheader"], text=True)
    .strip()
    .splitlines()
)
assert len(gpu_uuids) == 1, f"Unexpected visible devices: {gpu_uuids}"
result = {
    "cuda": True,
    "device_name": torch.cuda.get_device_name(),
    "gpu_uuids": gpu_uuids,
    "matrix_sum": value,
    "input": text,
}
print(json.dumps(result))
Path("/outputs/result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
