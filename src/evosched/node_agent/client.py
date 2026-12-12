import base64
import hashlib
from pathlib import Path

import httpx

from evosched.sdk.models import ExecutionSpec, FileRecord, JobStatus, LogChunk, NodeReport, StatusUpdate


class ControlClient:
    def __init__(self, server: str, token: str | None = None):
        self.http = httpx.Client(
            base_url=server.rstrip("/") + "/api/v1/agent/",
            headers={"Authorization": f"Bearer {token}"} if token else {},
            timeout=httpx.Timeout(120, connect=3, pool=3, read=10),
            trust_env=False,
        )

    def close(self):
        self.http.close()

    def heartbeat(self, report: NodeReport):
        self.http.post("heartbeat", json=report.model_dump(mode="json")).raise_for_status()

    def assignments(self, node_id: str):
        response = self.http.get(f"nodes/{node_id}/assignments")
        response.raise_for_status()
        return [ExecutionSpec.model_validate(item) for item in response.json()]

    def status(
        self, spec: ExecutionSpec, status: JobStatus, *, exit_code=None, error=None, cleanup_confirmed=False
    ):
        update = StatusUpdate(
            node_id=spec.node_id,
            allocation_id=spec.allocation_id,
            status=status,
            exit_code=exit_code,
            error=error,
            cleanup_confirmed=cleanup_confirmed,
        )
        self.http.post(f"jobs/{spec.job_id}/status", json=update.model_dump(mode="json")).raise_for_status()

    def log(self, spec: ExecutionSpec, offset: int, data: bytes) -> int:
        chunk = LogChunk(
            node_id=spec.node_id,
            allocation_id=spec.allocation_id,
            offset=offset,
            data=base64.b64encode(data).decode("ascii"),
        )
        response = self.http.post(f"jobs/{spec.job_id}/logs", json=chunk.model_dump(mode="json"))
        response.raise_for_status()
        return response.json()["next_offset"]

    def download(self, spec: ExecutionSpec, record: FileRecord, dest: Path):
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and dest.stat().st_size == record.size_bytes:
            with dest.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == record.sha256:
                    return
        temp = dest.with_suffix(dest.suffix + ".partial")
        try:
            digest = hashlib.sha256()
            size = 0
            with self.http.stream(
                "GET",
                f"jobs/{spec.job_id}/inputs/{record.id}",
                params={"node_id": spec.node_id, "allocation_id": spec.allocation_id},
            ) as response:
                response.raise_for_status()
                with temp.open("wb") as output:
                    for chunk in response.iter_bytes():
                        digest.update(chunk)
                        size += len(chunk)
                        output.write(chunk)
            if digest.hexdigest() != record.sha256 or size != record.size_bytes:
                raise ValueError(f"Checksum mismatch for {record.name}")
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)

    def upload(self, spec: ExecutionSpec, path: Path, relative: str):
        with path.open("rb") as f:
            response = self.http.post(
                f"jobs/{spec.job_id}/outputs",
                data={"node_id": spec.node_id, "allocation_id": spec.allocation_id, "name": relative},
                files={"file": (path.name, f, "application/octet-stream")},
            )
            response.raise_for_status()
