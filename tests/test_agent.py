import socket
import threading
import time

import httpx
import uvicorn

from evosched.control_plane.api import create_app
from evosched.node_agent.agent import NodeAgent
from evosched.node_agent.client import ControlClient
from evosched.node_agent.collector import MockCollector
from evosched.node_agent.executor import ExclusiveGPURuntime, MockExecutor
from evosched.sdk.models import ExecutionSpec


def wait_for(predicate, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.08)
    raise AssertionError("Condition did not become true")


def test_real_http_agent_end_to_end(tmp_path):
    app = create_app(tmp_path / "control", offline_after=0.5, api_token="user", node_token="node")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    client = ControlClient(url, "node")
    agent = NodeAgent(
        "mock-node",
        "Mock node",
        client,
        MockCollector("mock-node", 1),
        MockExecutor(0.9),
        tmp_path / "agent",
        interval=0.1,
    )
    agent_thread = threading.Thread(target=agent.run, daemon=True)
    try:
        wait_for(lambda: server.started)
        agent_thread.start()
        with httpx.Client(
            base_url=url + "/api/v1", headers={"Authorization": "Bearer user"}, timeout=5, trust_env=False
        ) as user:
            wait_for(lambda: user.get("/nodes").json())
            image = user.post(
                "/images", json={"name": "Demo image", "reference": "example.invalid/mock:1"}
            ).json()
            record = user.post("/files", files={"file": ("input.txt", b"example input")}).json()
            base = {
                "image_id": image["id"],
                "executor": "mock",
                "input_file_ids": [record["id"]],
                "resources": {"cpu_cores": 1, "memory_mib": 512, "gpu_count": 1},
            }
            first = user.post("/jobs", json={**base, "name": "first", "command": "mock-success"}).json()
            second = user.post("/jobs", json={**base, "name": "second", "command": "mock-fail"}).json()
            assert first["status"] == "scheduled"
            assert second["status"] == "queued"

            def completed(job_id):
                job = user.get(f"/jobs/{job_id}").json()
                return job if job["status"] in ("succeeded", "failed") else None

            assert wait_for(lambda: completed(first["id"]))["status"] == "succeeded"
            failure = wait_for(lambda: completed(second["id"]))
            assert failure["status"] == "failed"
            assert "Simulated execution failure" in failure["error"]
            assert "SIMULATION" in user.get(f"/jobs/{first['id']}/logs").text
            results = user.get(f"/jobs/{first['id']}/outputs").json()
            assert len(results) == 1
            result = user.get(f"/files/{results[0]['id']}").json()
            assert result["simulated"] is True and result["inputs"] == ["input.txt"]
            local_input = tmp_path / "agent" / first["allocation_id"] / "inputs" / record["id"] / "input.txt"
            assert local_input.read_bytes() == b"example input"
            assert user.get("/nodes").json()[0]["reserved_gpu_uuids"] == []
            agent.stop()
            agent_thread.join(5)
            wait_for(lambda: not user.get("/nodes").json()[0]["online"])
    finally:
        agent.stop()
        if agent_thread.is_alive():
            agent_thread.join(5)
        client.close()
        server.should_exit = True
        thread.join(5)
        sock.close()


def test_exclusive_runtime_requests_assigned_uuid_only():
    spec = ExecutionSpec(
        job_id="j",
        allocation_id="a",
        node_id="n",
        image="cuda",
        command="nvidia-smi",
        resources={"cpu_cores": 1, "memory_mib": 256, "gpu_count": 1},
        gpu_uuids=["GPU-specific-uuid"],
        inputs=[],
        executor="docker",
        status="scheduled",
    )
    req = ExclusiveGPURuntime().container_options(spec)["device_requests"][0]
    assert req["DeviceIDs"] == ["GPU-specific-uuid"]
    assert req["Capabilities"] == [["gpu"]]
    assert ExclusiveGPURuntime().container_options(spec.model_copy(update={"gpu_uuids": []})) == {}
