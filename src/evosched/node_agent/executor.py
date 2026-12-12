import json
import logging
import os
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from evosched.sdk.models import ExecutionSpec

log = logging.getLogger(__name__)


@dataclass
class ExecutionResult:
    exit_code: int | None
    error: str | None = None


class GPURuntime(Protocol):
    def container_options(self, spec: ExecutionSpec) -> dict: ...


class ExclusiveGPURuntime:
    """Bind whole devices by UUID. Future HAMi and SM adapters implement this interface."""

    def container_options(self, spec: ExecutionSpec) -> dict:
        if not spec.gpu_uuids:
            return {}
        from docker.types import DeviceRequest

        return {"device_requests": [DeviceRequest(device_ids=spec.gpu_uuids, capabilities=[["gpu"]])]}


class Executor(Protocol):
    mode: str

    def ready(self) -> tuple[bool, str | None]: ...

    def execute(
        self,
        spec: ExecutionSpec,
        workdir: Path,
        on_running: Callable[[], None],
        on_logs: Callable[[bytes], None],
    ) -> ExecutionResult: ...

    def cleanup(self, spec: ExecutionSpec) -> None: ...


class DockerExecutor:
    mode = "docker"

    def __init__(self, runtime: GPURuntime | None = None, allow_network: bool = False):
        self.runtime = runtime or ExclusiveGPURuntime()
        self.allow_network = allow_network

    def ready(self):
        import docker

        try:
            with closing(docker.from_env(timeout=3)) as client:
                client.ping()
            return True, None
        except Exception as exc:
            return False, f"Docker unavailable: {str(exc)[:1500]}"

    @staticmethod
    def _name(spec):
        return f"evosched-{spec.allocation_id}"

    def _existing(self, client, spec):
        from docker.errors import NotFound

        try:
            container = client.containers.get(self._name(spec))
        except NotFound:
            return None
        if container.labels.get("evosched.allocation_id") != spec.allocation_id:
            raise RuntimeError("Container name exists but allocation label does not match")
        return container

    def execute(self, spec, workdir, on_running, on_logs):
        import docker
        from docker.errors import ImageNotFound
        from docker.types import LogConfig

        marker = workdir / "container-attempted"
        with closing(docker.from_env(timeout=60)) as client:
            container = self._existing(client, spec)
            if container is None:
                if marker.exists():
                    return ExecutionResult(
                        None, "Previously created container is missing; refusing to replay"
                    )
                try:
                    client.images.get(spec.image)
                except ImageNotFound:
                    client.images.pull(spec.image)
                # Persistent intent and deterministic name prevent launching a second container on retry.
                with marker.open("x", encoding="utf-8") as f:
                    f.write(spec.allocation_id)
                    f.flush()
                    os.fsync(f.fileno())
                container = client.containers.create(
                    image=spec.image,
                    command=["/bin/sh", "-lc", spec.command],
                    entrypoint=[],
                    name=self._name(spec),
                    labels={"evosched.allocation_id": spec.allocation_id, "evosched.job_id": spec.job_id},
                    volumes={
                        str((workdir / "inputs").resolve()): {"bind": "/inputs", "mode": "ro"},
                        str((workdir / "outputs").resolve()): {"bind": "/outputs", "mode": "rw"},
                    },
                    working_dir="/outputs",
                    nano_cpus=round(spec.resources.cpu_cores * 1_000_000_000),
                    mem_limit=spec.resources.memory_mib * 1024 * 1024,
                    network_disabled=not self.allow_network,
                    security_opt=["no-new-privileges:true"],
                    log_config=LogConfig(type="json-file", config={"max-size": "2m", "max-file": "1"}),
                    **self.runtime.container_options(spec),
                )
            container.reload()
            if container.status == "created":
                container.start()
            on_running()
            while True:
                container.reload()
                on_logs(container.logs(stdout=True, stderr=True))
                if container.status in ("exited", "dead"):
                    state = container.attrs["State"]
                    code = int(state.get("ExitCode", 1))
                    if state.get("OOMKilled"):
                        return ExecutionResult(code, "Container out of memory")
                    if state.get("Error"):
                        return ExecutionResult(code, str(state["Error"]))
                    return ExecutionResult(code, None if code == 0 else f"Container exited with code {code}")
                time.sleep(1)

    def cleanup(self, spec):
        import docker
        from docker.errors import NotFound

        with closing(docker.from_env(timeout=60)) as client:
            container = self._existing(client, spec)
            if container is None:
                return
            try:
                container.reload()
                if container.status in ("running", "restarting", "paused"):
                    if container.status == "paused":
                        container.unpause()
                    container.stop(timeout=5)
                container.remove()
            except NotFound:
                pass
            if self._existing(client, spec) is not None:
                raise RuntimeError("Container still exists after cleanup")


class MockExecutor:
    """Deterministic simulation. Never executes user-supplied commands on the host."""

    mode = "mock"

    def __init__(self, seconds: float = 3):
        self.seconds = seconds

    def ready(self):
        return True, None

    def execute(self, spec, workdir, on_running, on_logs):
        on_running()
        start = f"[SIMULATION] {spec.image}\n[SIMULATION] command: {spec.command}\n".encode()
        on_logs(start)
        time.sleep(self.seconds)
        if spec.command.strip().lower() in ("mock-fail", "exit 1"):
            on_logs(start + b"[SIMULATION] intentional failure\n")
            return ExecutionResult(1, "Simulated execution failure")
        files = [f.name for f in spec.inputs]
        summary = {
            "simulated": True,
            "job_id": spec.job_id,
            "command": spec.command,
            "gpu_uuids": spec.gpu_uuids,
            "inputs": files,
        }
        (workdir / "outputs" / "result.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        on_logs(start + b"[SIMULATION] result.json created\n[SIMULATION] exited 0\n")
        return ExecutionResult(0)

    def cleanup(self, spec):
        return None
