import base64
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from evosched.control_plane.api import create_app
from evosched.control_plane.store import Store
from evosched.sdk.models import ImageCreate, JobCreate, NodeReport, PlacementDecision


def report(node_id="node-a", uuid=None, *, executor="mock", available=8192, ready=True):
    return {
        "node_id": node_id,
        "name": node_id,
        "executor": executor,
        "ready": ready,
        "resources": {
            "cpu_total_cores": 8,
            "cpu_percent": 12,
            "memory_total_mib": 8192,
            "memory_available_mib": available,
            "gpus": [
                {
                    "uuid": uuid or f"GPU-{node_id}",
                    "name": "Test GPU",
                    "memory_total_mib": 8192,
                    "memory_used_mib": 0,
                    "utilization_percent": 0,
                    "allocatable": True,
                }
            ],
        },
    }


def image(client):
    response = client.post("/api/v1/images", json={"name": "CUDA", "reference": "test/cuda:1"})
    assert response.status_code == 201, response.text
    return response.json()


def task(client, image_id, name="job", **kwargs):
    spec = {
        "name": name,
        "image_id": image_id,
        "command": "mock-success",
        "executor": "mock",
        "resources": {"cpu_cores": 1, "memory_mib": 512, "gpu_count": 1},
        **kwargs,
    }
    response = client.post("/api/v1/jobs", json=spec)
    assert response.status_code == 201, response.text
    return response.json()


def status(client, job, new, **kwargs):
    return client.post(
        f"/api/v1/agent/jobs/{job['id']}/status",
        json={
            "node_id": job["node_id"],
            "allocation_id": job["allocation_id"],
            "status": new,
            **kwargs,
        },
    )


def test_image_file_submit_complete_and_release(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        img = image(client)
        assert client.get("/api/v1/images").json()[0]["reference"] == "test/cuda:1"
        assert (
            client.post("/api/v1/images", json={"name": "Duplicate", "reference": "test/cuda:1"}).status_code
            == 409
        )
        f = client.post("/api/v1/files", files={"file": ("input.txt", b"hello")}).json()
        assert client.get(f"/api/v1/files/{f['id']}").content == b"hello"
        assert client.post("/api/v1/agent/heartbeat", json=report()).status_code == 200
        first = task(client, img["id"], input_file_ids=[f["id"]])
        second = task(client, img["id"], "second")
        assert first["status"] == "scheduled"
        assert second["status"] == "queued"
        assert "GPU" in second["queue_reason"]
        assignment = client.get("/api/v1/agent/nodes/node-a/assignments").json()[0]
        assert assignment["allocation_id"] == first["allocation_id"]
        assert assignment["gpu_uuids"] == ["GPU-node-a"]
        path = f"/api/v1/agent/jobs/{first['id']}"
        params = {"node_id": "node-a", "allocation_id": first["allocation_id"]}
        assert client.get(f"{path}/inputs/{f['id']}", params=params).content == b"hello"
        assert (
            client.get(f"{path}/inputs/{f['id']}", params={**params, "allocation_id": "invalid"}).status_code
            == 403
        )
        assert status(client, first, "running").status_code == 200
        assert status(client, first, "preparing").json()["status"] == "running"
        assert status(client, first, "succeeded", exit_code=0).status_code == 422
        assert (
            status(
                client, first, "failed", error="oops", cleanup_confirmed=True, allocation_id="other"
            ).status_code
            == 409
        )
        raw = b"hello\n"
        chunk = {**params, "offset": 0, "data": base64.b64encode(raw).decode()}
        assert client.post(f"{path}/logs", json=chunk).json()["next_offset"] == len(raw)
        assert client.post(f"{path}/logs", json=chunk).json()["next_offset"] == len(raw)
        longer = {**chunk, "data": base64.b64encode(raw + b"done\n").decode()}
        assert client.post(f"{path}/logs", json=longer).json()["next_offset"] == len(raw) + 5
        assert client.get(f"/api/v1/jobs/{first['id']}/logs").text == "hello\ndone\n"
        output = client.post(
            f"{path}/outputs", data={**params, "name": "result.txt"}, files={"file": ("result.txt", b"done")}
        ).json()
        duplicate = client.post(
            f"{path}/outputs", data={**params, "name": "result.txt"}, files={"file": ("result.txt", b"done")}
        ).json()
        assert output["id"] == duplicate["id"]
        assert (
            status(client, first, "succeeded", exit_code=0, cleanup_confirmed=True).json()["status"]
            == "succeeded"
        )
        assert client.get(f"/api/v1/jobs/{second['id']}").json()["status"] == "scheduled"
        assert client.get(f"/api/v1/files/{output['id']}").content == b"done"
        events = client.get(f"/api/v1/jobs/{first['id']}/events").json()
        decision = next(e for e in events if e["type"] == "scheduler.allocated")
        assert decision["payload"]["policy"] == "fifo-first-fit/v1"
        assert decision["payload"]["resource_snapshot"][0]["node_id"] == "node-a"
        assert any(e["type"] == "scheduler.released" for e in events)


def test_multiple_nodes_offline_and_allocation_retention(tmp_path):
    app = create_app(tmp_path, offline_after=0.1)
    with TestClient(app) as client:
        img = image(client)
        client.post("/api/v1/agent/heartbeat", json=report())
        first = task(client, img["id"])
        assert first["node_id"] == "node-a"
        # Simulate expiry deterministically instead of depending on machine timing.
        with app.state.store.connect(True) as conn:
            conn.execute("UPDATE nodes SET last_seen=?", (time.time() - 10,))
        second = task(client, img["id"], "second")
        assert second["status"] == "queued"
        assert client.get("/api/v1/nodes").json()[0]["reserved_gpu_uuids"] == ["GPU-node-a"]
        assert client.get(f"/api/v1/jobs/{first['id']}").json()["node_online"] is False
        assert client.get("/api/v1/agent/nodes/node-a/assignments").status_code == 409
        dup = client.post("/api/v1/agent/heartbeat", json=report("duplicate", "GPU-node-a"))
        assert dup.status_code == 409
        assert client.post("/api/v1/agent/heartbeat", json=report("node-b")).status_code == 200
        assert client.get(f"/api/v1/jobs/{second['id']}").json()["node_id"] == "node-b"
        assert any(e["type"] == "node.offline" for e in client.get("/api/v1/events").json())
        assert (
            status(client, first, "failed", exit_code=1, error="GPU failed", cleanup_confirmed=True).json()[
                "error"
            ]
            == "GPU failed"
        )
        assert client.get("/api/v1/nodes").json()[0]["reserved_gpu_uuids"] == []


def test_auth_and_upload_validation(tmp_path):
    with TestClient(create_app(tmp_path, api_token="user", node_token="node", max_file_bytes=5)) as client:
        assert client.get("/api/v1/jobs").status_code == 401
        user = {"Authorization": "Bearer user"}
        node = {"Authorization": "Bearer node"}
        assert client.get("/api/v1/jobs", headers=user).status_code == 200
        assert client.post("/api/v1/agent/heartbeat", json=report(), headers=user).status_code == 401
        assert client.post("/api/v1/agent/heartbeat", json=report(), headers=node).status_code == 200
        assert (
            client.post("/api/v1/files", files={"file": ("large.txt", b"123456")}, headers=user).status_code
            == 413
        )
        assert (
            client.post(
                "/api/v1/files", files={"file": ("../private.txt", b"data")}, headers=user
            ).status_code
            == 400
        )
        assert client.get("/api/v1/files", headers=user).json() == []


def test_concurrent_admission_and_restart(tmp_path):
    path = tmp_path / "state.sqlite3"
    store = Store(path)
    img = store.add_image(ImageCreate(name="CUDA", reference="test/cuda:1"))
    store.report(NodeReport.model_validate(report()))
    spec = JobCreate(
        name="concurrent",
        image_id=img.id,
        command="echo",
        executor="mock",
        resources={"cpu_cores": 1, "memory_mib": 256, "gpu_count": 1},
    )
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = list(pool.map(lambda _: store.submit(spec), range(12)))
    assert sum(j.status == "scheduled" for j in jobs) == 1
    assert sum(j.status == "queued" for j in jobs) == 11
    restored = Store(path)
    assert len(restored.jobs()) == 12
    assert len(restored.assignments("node-a")) == 1
    assert restored.nodes()[0].reserved_gpu_uuids == ["GPU-node-a"]


def test_malicious_or_broken_plugin_cannot_commit(tmp_path):
    class BadPolicy:
        def plan(self, job, nodes):
            return PlacementDecision(
                node_id="node-a", gpu_uuids=["Not-a-real-GPU"], reason="bad", policy="bad"
            )

    store = Store(tmp_path / "db.sqlite", scheduler=BadPolicy())
    img = store.add_image(ImageCreate(name="CUDA", reference="test/cuda:1"))
    store.report(NodeReport.model_validate(report()))
    job = store.submit(
        JobCreate(
            name="invalid",
            image_id=img.id,
            command="x",
            executor="mock",
            resources={"cpu_cores": 1, "memory_mib": 256, "gpu_count": 1},
        )
    )
    assert job.status == "queued"
    assert job.queue_reason == "Policy proposed invalid allocation"


def test_mock_and_real_jobs_never_mix(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        img = image(client)
        client.post("/api/v1/agent/heartbeat", json=report())
        queued = task(client, img["id"], executor="docker")
        assert queued["status"] == "queued"
        assert "executor mismatch" in queued["queue_reason"]
        client.post("/api/v1/agent/heartbeat", json=report("real", executor="docker", ready=False))
        assert client.get(f"/api/v1/jobs/{queued['id']}").json()["status"] == "queued"
