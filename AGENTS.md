# EvoSched development conventions

* This is a research infrastructure project: keep control plane and node agent separate.
* Change shared API contracts in `src/evosched/sdk/models.py`, update relevant tests and docs.
* Scheduling policy proposes placement; only the core commits and releases allocations.
* Do not release GPU or CPU/memory reservations before cleanup is confirmed. Retain allocations on node loss.
* Mock and real executor modes must remain distinct; never execute user commands on the host in mock mode.
* Keep new policies, collectors, runtimes and executors independently replaceable.
* Record placement reasons and resource snapshots for future replay and agent analysis.
* Run `python -m pytest -q` and `cd web && npm run build` before committing. Real NVIDIA tests are opt-in.
* Do not commit credentials, runtime data, virtual environments, node_modules or container images.
