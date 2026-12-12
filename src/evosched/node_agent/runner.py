import json
import logging
import os
from dataclasses import asdict
from pathlib import Path

import httpx

from evosched.node_agent.client import ControlClient
from evosched.node_agent.executor import ExecutionResult, Executor
from evosched.sdk.models import ExecutionSpec, JobStatus

log = logging.getLogger(__name__)
LOG_LIMIT = 10 * 1024 * 1024


def atomic_write(path: Path, data: bytes):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


class TaskRunner:
    """Prepare, execute, persist outcome and clear the allocation only after cleanup."""

    def __init__(self, client: ControlClient, executor: Executor, root: Path):
        self.client = client
        self.executor = executor
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def run(self, spec: ExecutionSpec):
        if spec.executor != self.executor.mode:
            raise RuntimeError("Assignment executor mismatch; refusing to run")
        workdir = self.root / spec.allocation_id
        workdir.mkdir(exist_ok=True)
        (workdir / "inputs").mkdir(exist_ok=True)
        (workdir / "outputs").mkdir(exist_ok=True)
        result_path = workdir / "execution-result.json"
        logs = workdir / "logs.bin"
        last_snapshot_path = workdir / "last-snapshot.bin"
        offset_path = workdir / "log-offset"

        def append(data: bytes):
            if data:
                size = logs.stat().st_size if logs.exists() else 0
                if size < LOG_LIMIT:
                    with logs.open("ab") as output:
                        output.write(data[: LOG_LIMIT - size])
                        if size + len(data) > LOG_LIMIT:
                            output.write(b"\n[EvoSched] Log limit reached. Additional output omitted.\n")

        def flush_logs():
            if not logs.exists():
                return
            offset = int(offset_path.read_text()) if offset_path.exists() else 0
            with logs.open("rb") as f:
                f.seek(offset)
                while chunk := f.read(32 * 1024):
                    next_offset = self.client.log(spec, offset, chunk)
                    if next_offset <= offset:
                        raise RuntimeError("Unexpected server log offset")
                    offset = next_offset
                    atomic_write(offset_path, str(offset).encode("ascii"))
                    f.seek(offset)

        def on_logs(snapshot: bytes):
            previous = last_snapshot_path.read_bytes() if last_snapshot_path.exists() else b""
            if snapshot.startswith(previous):
                append(snapshot[len(previous) :])
            elif snapshot != previous:
                append(b"\n[EvoSched] Docker log window rotated or changed.\n" + snapshot)
            atomic_write(last_snapshot_path, snapshot)
            try:
                flush_logs()
            except httpx.HTTPError:
                log.debug("Log delivery delayed for %s", spec.job_id)

        def on_running():
            try:
                self.client.status(spec, JobStatus.RUNNING)
            except httpx.HTTPError:
                log.warning("Running status delivery delayed for %s", spec.job_id)

        if not result_path.exists():
            # Do not start a newly assigned task while the control plane is unreachable.
            self.client.status(spec, JobStatus.PREPARING)
            try:
                for record in spec.inputs:
                    self.client.download(spec, record, workdir / "inputs" / record.id / record.name)
            except httpx.HTTPError:
                raise  # Retry transfer on the next assignment poll.
            except Exception as exc:
                result = ExecutionResult(None, f"Input preparation failed: {exc}")
            else:
                try:
                    result = self.executor.execute(spec, workdir, on_running, on_logs)
                except Exception as exc:
                    result = ExecutionResult(None, f"Execution error: {exc}")
            if result.error:
                append(f"\n[EvoSched] {result.error}\n".encode("utf-8", errors="replace"))
            atomic_write(result_path, json.dumps(asdict(result), ensure_ascii=False).encode("utf-8"))
        else:
            result = ExecutionResult(**json.loads(result_path.read_text(encoding="utf-8")))

        try:
            self.executor.cleanup(spec)
        except Exception as exc:
            message = f"Cleanup not confirmed; resources remain reserved: {exc}"
            log.warning("%s: %s", spec.job_id, message)
            marker = workdir / "cleanup-warning.txt"
            if not marker.exists() or marker.read_text(encoding="utf-8") != message:
                append(f"\n[EvoSched] {message}\n".encode("utf-8", errors="replace"))
                atomic_write(marker, message.encode("utf-8", errors="replace"))
            flush_logs()
            raise

        # Upload every regular output, including partial outputs from failed jobs.
        for path in sorted((workdir / "outputs").rglob("*")):
            if path.is_symlink():
                continue
            if not path.is_file():
                continue
            output_root = (workdir / "outputs").resolve()
            if not path.resolve().is_relative_to(output_root):
                continue
            try:
                self.client.upload(spec, path, path.relative_to(workdir / "outputs").as_posix())
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (400, 413, 422):
                    msg = f"Output upload rejected: {path.name} (HTTP {exc.response.status_code})"
                    if not result.error or msg not in result.error:
                        result.error = f"{result.error}; {msg}" if result.error else msg
                        append(f"\n[EvoSched] {msg}\n".encode())
                        atomic_write(result_path, json.dumps(asdict(result)).encode())
                else:
                    raise
        flush_logs()
        self.client.status(
            spec,
            JobStatus.SUCCEEDED if result.exit_code == 0 and result.error is None else JobStatus.FAILED,
            exit_code=result.exit_code,
            error=(result.error[:8000] if result.error else None)
            or (None if result.exit_code == 0 else "Unknown execution failure"),
            cleanup_confirmed=True,
        )
        log.info("Finished job %s, exit_code=%s", spec.job_id, result.exit_code)
