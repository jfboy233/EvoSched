# EvoSched

**An agent-native, pluggable scheduling framework for AI infrastructure.**

v0.0.1 是可在单节点上运行的最小控制面与节点执行系统。支持镜像池、数据文件、任务提交、GPU 独占调度、日志和结果回传。控制面与节点 Agent 使用独立进程和 HTTP 接口，可以扩展到同一局域网的多台计算节点。

## Architecture

```text
Web / REST client
       │
Control Plane (FastAPI)
  ├─ Image & File Manager
  ├─ Job / Resource Manager ── Scheduler plugin
  └─ SQLite (WAL) + local file storage + event trace
       │  HTTP / JSON (API v1)
Node Agent (Python)
  ├─ heartbeat + resource collector
  ├─ file transfer
  └─ executor ── GPU runtime ── Docker Engine / NVIDIA Container Toolkit
       │
       └─ workload container: /inputs (read-only), /outputs (read-write)
```

| Layer | Technology |
| --- | --- |
| Control Plane | Python, FastAPI, Pydantic, SQLite WAL |
| Node Agent | Python, HTTPX, psutil, Docker SDK |
| GPU Runtime | NVIDIA Container Toolkit; UUID-based whole GPU allocation |
| Web | React, TypeScript, Vite |
| API / extensions | OpenAPI, JSON, Python Protocol interfaces |

## 1. Quick start (simulation / no GPU required)

Requirements: Python 3.11+, Node.js 20.19+ or 22.12+ (to build the dashboard). Python and Node must be available on PATH.

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
cd web && npm ci && npm run build && cd ..
python examples/run_local.py
```

### Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
Set-Location web
npm ci
npm run build
Set-Location ..
.\.venv\Scripts\python.exe examples/run_local.py
```

Open **http://127.0.0.1:8000**. The local runner starts a Control Plane and a Node Agent
in separate processes, using dedicated data directories under `data/local` by default.
The mock node reports one simulated GPU. No Docker or NVIDIA hardware is needed.
**Mock does not run submitted commands on the host and does not simulate actual GPU computation.**

In a second terminal, with the same environment:

```bash
python examples/demo.py --executor mock
```

This registers an example image, uploads a file, submits two jobs competing for one
simulated GPU, waits for completion, prints their logs and verifies that the GPU is released.
One job deliberately fails. Use the dashboard to inspect the jobs, download their outputs,
and view scheduling traces. Alternatively create the image, file, and jobs from the dashboard.

On Windows, replace `python` with `.\.venv\Scripts\python.exe` if not using the activated environment.
Press Ctrl+C in the runner to stop both services.

## 2. Real Docker / NVIDIA GPU execution

Recommended compute node: Linux with an NVIDIA driver, Docker Engine, and
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
Prepare drivers and Docker separately. Verify:

```bash
nvidia-smi
docker info
# Replace this reference with a locally available, driver-compatible CUDA container image.
docker run --rm --gpus all <cuda-image> nvidia-smi
```

After installing EvoSched and building the web in step 1, start two independent services:

```bash
evosched-control --host 127.0.0.1 --port 8000 --data-dir data/control
# In another terminal:
evosched-agent --url http://127.0.0.1:8000 --node-id gpu-node-01 --executor docker
```

Or launch the same two modules locally with `python examples/run_local.py --executor docker`.

Use the web interface to add a CUDA/PyTorch image available to your node, submit a real
Docker job, and request a GPU. A GPU is selected by UUID, not by a volatile device index.
CPU and memory quotas are applied using Docker.

For a real PyTorch end-to-end example, specify a locally cached or accessible PyTorch CUDA
image that supports your GPU and driver, with Python, PyTorch and nvidia-smi present:

```bash
python examples/demo.py --executor docker --image <compatible-pytorch-image> --timeout 600
```

The script uploads a small Python workload and input data. The workload asserts CUDA
availability, runs GPU matrix multiplication, and writes a JSON output with the device UUID
and computation result. A real job is never automatically routed to a simulated node.

### Workload filesystem contract

* Every selected input file is fetched by ID and verified by SHA-256.
* The container sees it at `/inputs/<file-id>/<original-name>` (read-only).
* The working directory is `/outputs`; write results here. The agent uploads regular files to the control plane.
* User commands are run inside the container via `/bin/sh -lc`.
* Task networking is off by default. Use the agent flag `--allow-task-network` only on a trusted node if required.
* GPU allocation is exclusive among EvoSched-controlled jobs. Use dedicated compute resources;
  external GPU processes are not controlled by EvoSched. GPUs reporting over the idle
  threshold (256 MiB by default) are not considered newly available.

## 3. Multiple nodes on a trusted network

The protocol already supports multiple unique node IDs. For non-loopback binding,
set two different secrets **before launching** the control plane (create your own values):

```bash
export EVOSCHED_API_TOKEN='<user-token>'
export EVOSCHED_NODE_TOKEN='<node-token>'
evosched-control --host 0.0.0.0 --port 8000
```

On each compute node, configure `EVOSCHED_NODE_TOKEN` and use a unique stable ID:

```bash
export EVOSCHED_NODE_TOKEN='<node-token>'
evosched-agent --url http://<control-plane-address>:8000 --node-id node-01 --executor docker
```

Select **API Token** in the dashboard and enter the user token. The node token is not needed
by dashboard users. Use a firewall and HTTPS reverse proxy for network deployment; this
initial version is intended only for trusted users/nodes, not a public multi-tenant service.
Keep each node's execution data directory intact across restarts, and do not start multiple
agents with the same identity. Default heartbeat interval is 3 seconds, offline threshold 15 seconds.

For testing two logical nodes without hardware, launch two mock agents with different IDs and
data directories, for example `--node-id mock-a --executor mock` and `--node-id mock-b --executor mock`.

## 4. API & observability

* OpenAPI: `GET /openapi.json`; interactive documentation: `/docs` (its standard assets may require connectivity).
* `GET /api/v1/health`, `/nodes`, `/images`, `/files`, `/jobs`.
* `POST /api/v1/jobs` takes image ID, command, CPU cores, memory MiB, GPU count, inputs and executor mode.
* `GET /api/v1/jobs/{id}/logs`, `/outputs`, `/events`.
* `GET /api/v1/events` includes node availability, task lifecycle, resource snapshots,
  candidate decisions, policy version, allocation IDs and release events.
* The dashboard assets are local after the build; no CDN is used. Air-gapped nodes need Python
  wheels, npm dependencies/build assets, and container images staged in advance.

See [architecture and API contract](docs/architecture.md) for reference and plugin examples.

## 5. Tests

```bash
python -m pytest -q
cd web && npm run build
```

Automated tests exercise concurrent admission, resource conflicts, offline nodes,
deduplicated uploads/logs, authorization, persistence, invalid plugin decisions, and end-to-end
HTTP agent execution with a simulated GPU. GPU device binding is unit tested.

The optional real-GPU test requires a Docker/NVIDIA Linux node. Run explicitly with a
compatible CUDA image:

```bash
EVOSCHED_GPU_TEST_IMAGE=<cuda-image> python -m pytest -q tests/test_docker_gpu.py
```

The optional test is skipped otherwise. Do not treat a successful mock test as confirmation
that real GPU execution works on your hardware.

## 6. Known v0.0.1 boundaries

* Whole GPUs only; HAMi/libvgpu and Green Context/libsmctrl adapters are future research.
* One central database, no distributed control plane or cross-network gateway.
* Static image references; no bundled registry. Images are pulled by the node if not already local.
* Current metrics, persistent events/logs/results; no historical metrics database.
* No per-user RBAC, production sandbox, cancellation, automatic retry migration, or cluster-wide external-resource enforcement.
* A lost node retains active allocations until it reconnects and confirms cleanup. In particular,
  an agent data directory or container lost unexpectedly is not silently replayed.
* Default limit of 512 MiB per transferred file and approximately 10 MiB retained task logs.
  Long-term retention and storage quotas are not yet implemented.

## Repository

```text
src/evosched/
  control_plane/  # API, persistence, resource manager
  node_agent/     # collector, client, runner, Docker/mock executor
  sdk/            # shared versioned API models
  plugins/        # default and replaceable scheduler interface
web/              # React management dashboard
examples/         # local demo and PyTorch GPU workload
docs/             # architecture and protocol
tests/            # automated contract and integration tests
```
