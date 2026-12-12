# EvoSched v0.0.1 design

## Processes and control flow

Control Plane owns the authoritative job, node, image, file, allocation and event records.
Node Agent polls assignments and reports facts. It never invents resource allocations.

1. A client creates an image reference, uploads files and submits a `JobCreate`.
2. The Control Plane scans queued jobs in creation order and invokes the scheduler using
   a `ResourceSnapshot` decorated with existing allocations.
3. The scheduler returns a `PlacementDecision`. In the same SQLite write transaction,
   the core independently checks online/ready state, executor mode, exact GPU UUIDs,
   CPU and memory capacity; then commits an allocation and trace.
4. An online Node Agent receives `ExecutionSpec` from its poll endpoint. It moves the job
   to preparing, verifies inputs, and creates a container with the assigned GPUs only.
5. During execution, the agent sends state and log bytes. It records execution outcome
   locally, confirms container cleanup, uploads outputs and sends terminal status.
6. The core releases reserved resources in the terminal-status transaction and runs the next job.

```text
queued ----> scheduled ----> preparing ----> running
                 |               |               |
                 +---------------+-------> failed or succeeded
                                          (cleanup confirmed)
```

The API has no automatic migration or retry of a running job. Node connectivity is
separate from job execution state; an offline node is excluded from new placements
while previous allocations remain reserved. Nodes are identified by stable IDs and
physical GPUs by UUID; overlapping different node registrations are rejected.

## Contract (API v1)

All endpoints below are prefixed with `/api/v1`.

| Module | Method and route | Meaning |
| --- | --- | --- |
| Image | GET, POST /images | List and create image references |
| File | GET, POST /files | List and upload input blobs (multipart) |
| File | GET /files/{id} | Download input or output by ID |
| Resource | GET /nodes | Capacity, actual usage, online/ready, reservations |
| Job | GET, POST /jobs | List jobs / submit spec |
| Job | GET /jobs/{id} | Current state, resource assignment, exit/error |
| Job | GET /jobs/{id}/logs | UTF-8 task log snapshot |
| Job | GET /jobs/{id}/outputs | Output file references |
| Trace | GET /events and /jobs/{id}/events | Recent structured events |
| Agent | POST /agent/heartbeat | NodeReport, resource snapshot |
| Agent | GET /agent/nodes/{node_id}/assignments | All active ExecutionSpecs for an online node |
| Agent | POST /agent/jobs/{id}/status | StatusUpdate (node ID and allocation ID mandatory) |
| Agent | POST /agent/jobs/{id}/logs | Byte offset and base64 log chunk |
| Agent | GET /agent/jobs/{id}/inputs/{file_id} | Assigned input only, node and allocation query parameters |
| Agent | POST /agent/jobs/{id}/outputs | Multipart file, relative name, node and allocation ID |

The shared models live in `src/evosched/sdk/models.py`; the live schema is generated at
`/openapi.json`. User and agent APIs support separate bearer tokens. Demo loopback binding
can omit tokens.

## Extension points

| Interface | Module | v0.0.1 implementation |
| --- | --- | --- |
| Scheduler | plugins/scheduler.py | FirstFitScheduler |
| ResourceCollector | node_agent/collector.py | NvidiaCollector / MockCollector |
| GPURuntime | node_agent/executor.py | ExclusiveGPURuntime |
| Executor | node_agent/executor.py | DockerExecutor / MockExecutor |
| EventSink | control_plane/events.py | SQLiteEventSink (atomic with allocation transactions) |
| StorageBackend | control_plane/storage.py | LocalStorage (content-verified blobs over HTTP) |

Scheduler example (a policy may rank candidates differently):

```python
from evosched.plugins.scheduler import FirstFitScheduler
from evosched.control_plane.api import create_app

class MyScheduler(FirstFitScheduler):
    version = "my-policy/v1"

    def plan(self, job, nodes):
        # Replace with your research policy. Return a PlacementDecision.
        return super().plan(job, nodes)

app = create_app("data/control", scheduler=MyScheduler())
```

Keep policies side-effect-free. The core does not accept invalid or conflicting resource
proposals; failed policies leave the task queued and report the reason. The default policy
scans jobs FIFO but allows later feasible jobs to proceed if an earlier job cannot fit.

The executor uses a deterministic container name plus allocation label and a durable
node-local outcome file. Duplicate polling does not start duplicate containers. On
restart, a surviving container can be inspected and the result can be retransmitted.
If a previously attempted container disappears before a result is recorded, the job
fails rather than silently rerunning. A failed cleanup keeps the job allocation held.
Logs and output posting are idempotent across network retries.

## Future increments

1. External scheduler plugin loading and offline replay tooling.
2. HAMi memory slicing and Green Context/libsmctrl compute-control adapters.
3. NFS/S3 storage adapters, event exporters, workspace services and OpenTelemetry.
4. Multi-cluster gateway, policy experimentation and Agent-controlled strategy iteration.
