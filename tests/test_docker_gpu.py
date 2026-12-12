"""Opt-in hardware validation on a configured Docker/NVIDIA compute node."""

import os
import uuid

import pytest

from evosched.node_agent.collector import NvidiaCollector
from evosched.node_agent.executor import DockerExecutor
from evosched.sdk.models import ExecutionSpec


@pytest.mark.skipif(not os.getenv("EVOSCHED_GPU_TEST_IMAGE"), reason="requires real Docker/NVIDIA GPU")
def test_real_gpu_container(tmp_path):
    image = os.environ["EVOSCHED_GPU_TEST_IMAGE"]
    executor = DockerExecutor()
    ready, error = executor.ready()
    assert ready, error
    device = next((g for g in NvidiaCollector().collect().gpus if g.allocatable), None)
    assert device, "No idle NVIDIA GPU found"
    spec = ExecutionSpec(
        job_id=uuid.uuid4().hex,
        allocation_id=uuid.uuid4().hex,
        node_id="gpu-test",
        image=image,
        command="nvidia-smi --query-gpu=uuid --format=csv,noheader > /outputs/gpu.txt",
        resources={"cpu_cores": 1, "memory_mib": 512, "gpu_count": 1},
        gpu_uuids=[device.uuid],
        inputs=[],
        executor="docker",
        status="scheduled",
    )
    (tmp_path / "inputs").mkdir()
    (tmp_path / "outputs").mkdir()
    (tmp_path / "inputs" / "input.txt").write_text("test")
    try:
        result = executor.execute(spec, tmp_path, lambda: None, lambda _logs: None)
        assert result.exit_code == 0 and result.error is None, result
        assert (tmp_path / "outputs" / "gpu.txt").read_text().strip().splitlines() == [device.uuid]
    finally:
        executor.cleanup(spec)
