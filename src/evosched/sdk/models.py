from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]
PositiveCPU = Annotated[float, Field(gt=0, le=4096, allow_inf_nan=False)]


class ProtocolModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class JobStatus(StrEnum):
    QUEUED = "queued"
    SCHEDULED = "scheduled"
    PREPARING = "preparing"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


ACTIVE = (JobStatus.SCHEDULED, JobStatus.PREPARING, JobStatus.RUNNING)
TERMINAL = (JobStatus.SUCCEEDED, JobStatus.FAILED)


class ResourceRequest(ProtocolModel):
    cpu_cores: PositiveCPU = 1
    memory_mib: int = Field(default=512, gt=0, le=16 * 1024 * 1024)
    gpu_count: int = Field(default=0, ge=0, le=128)


class GPUInfo(ProtocolModel):
    uuid: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    memory_total_mib: int = Field(ge=0)
    memory_used_mib: int = Field(ge=0)
    utilization_percent: float | None = Field(default=None, ge=0, le=100)
    allocatable: bool = True


class ResourceSnapshot(ProtocolModel):
    cpu_total_cores: int = Field(gt=0)
    cpu_percent: float = Field(ge=0, le=100)
    memory_total_mib: int = Field(gt=0)
    memory_available_mib: int = Field(ge=0)
    gpus: list[GPUInfo] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent(self):
        if self.memory_available_mib > self.memory_total_mib:
            raise ValueError("available memory exceeds total")
        if len({gpu.uuid for gpu in self.gpus}) != len(self.gpus):
            raise ValueError("duplicate GPU UUID")
        return self


class NodeReport(ProtocolModel):
    node_id: Identifier
    name: str = Field(min_length=1, max_length=128)
    executor: Literal["docker", "mock"]
    resources: ResourceSnapshot
    ready: bool = True
    error: str | None = Field(default=None, max_length=2000)


class ImageCreate(ProtocolModel):
    name: str = Field(min_length=1, max_length=128)
    reference: str = Field(min_length=1, max_length=512, pattern=r"^[^\s]+$")
    description: str = Field(default="", max_length=2000)


class ImageRecord(ImageCreate):
    id: str
    created_at: float


class FileRecord(ProtocolModel):
    id: str
    name: str
    size_bytes: int
    sha256: str
    created_at: float
    job_id: str | None = None


class JobCreate(ProtocolModel):
    name: str = Field(min_length=1, max_length=128)
    image_id: Identifier
    command: str = Field(min_length=1, max_length=16_384)
    resources: ResourceRequest = Field(default_factory=ResourceRequest)
    input_file_ids: list[Identifier] = Field(default_factory=list, max_length=100)
    # A real job can never silently run on the mock executor.
    executor: Literal["docker", "mock"] = "docker"

    @model_validator(mode="after")
    def unique_inputs(self):
        if len(set(self.input_file_ids)) != len(self.input_file_ids):
            raise ValueError("duplicate input file")
        return self


class ExecutionSpec(ProtocolModel):
    job_id: str
    allocation_id: str
    node_id: str
    image: str
    command: str
    resources: ResourceRequest
    gpu_uuids: list[str]
    inputs: list[FileRecord]
    executor: Literal["docker", "mock"]
    status: JobStatus


class JobRecord(JobCreate):
    id: str
    image_reference: str
    status: JobStatus
    created_at: float
    updated_at: float
    node_id: str | None = None
    allocation_id: str | None = None
    gpu_uuids: list[str] = Field(default_factory=list)
    exit_code: int | None = None
    error: str | None = None
    queue_reason: str | None = None
    node_online: bool | None = None


class NodeRecord(NodeReport):
    online: bool
    last_seen: float
    reserved_cpu_cores: float
    reserved_memory_mib: int
    pending_memory_mib: int = 0
    reserved_gpu_uuids: list[str]


class StatusUpdate(ProtocolModel):
    node_id: Identifier
    allocation_id: Identifier
    status: Literal[JobStatus.PREPARING, JobStatus.RUNNING, JobStatus.SUCCEEDED, JobStatus.FAILED]
    exit_code: int | None = None
    error: str | None = Field(default=None, max_length=8000)
    cleanup_confirmed: bool = False

    @model_validator(mode="after")
    def terminal_requires_cleanup(self):
        if self.status in TERMINAL and not self.cleanup_confirmed:
            raise ValueError("terminal status requires confirmed cleanup")
        if self.status == JobStatus.SUCCEEDED and self.exit_code != 0:
            raise ValueError("successful tasks must report exit code 0")
        if self.status == JobStatus.FAILED and not self.error:
            raise ValueError("failed tasks must report a reason")
        return self


class LogChunk(ProtocolModel):
    node_id: Identifier
    allocation_id: Identifier
    offset: int = Field(ge=0)
    # Base64 preserves byte offsets across Unicode and retransmission.
    data: str = Field(min_length=1, max_length=100_000)


class PlacementDecision(ProtocolModel):
    node_id: str | None = None
    gpu_uuids: list[str] = Field(default_factory=list)
    reason: str
    candidates: list[dict] = Field(default_factory=list)
    policy: str
