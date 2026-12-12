from typing import Protocol, Sequence

from evosched.sdk.models import JobRecord, NodeRecord, PlacementDecision


class Scheduler(Protocol):
    """A policy proposes a placement; only the control plane commits it."""

    def plan(self, job: JobRecord, nodes: Sequence[NodeRecord]) -> PlacementDecision: ...


class FirstFitScheduler:
    version = "fifo-first-fit/v1"

    def plan(self, job: JobRecord, nodes: Sequence[NodeRecord]) -> PlacementDecision:
        candidates: list[dict] = []
        chosen: NodeRecord | None = None
        chosen_gpus: list[str] = []
        request = job.resources
        for node in sorted(nodes, key=lambda n: n.node_id):
            gpu_ids = [
                g.uuid for g in node.resources.gpus if g.allocatable and g.uuid not in node.reserved_gpu_uuids
            ]
            cpu_free = max(0, node.resources.cpu_total_cores - node.reserved_cpu_cores)
            mem_free = max(
                0,
                min(
                    node.resources.memory_total_mib - node.reserved_memory_mib,
                    node.resources.memory_available_mib - node.pending_memory_mib,
                ),
            )
            reason = (
                "offline"
                if not node.online
                else "not ready"
                if not node.ready
                else "executor mismatch"
                if node.executor != job.executor
                else "insufficient CPU"
                if request.cpu_cores > cpu_free + 1e-8
                else "insufficient memory"
                if request.memory_mib > mem_free
                else "insufficient GPUs"
                if request.gpu_count > len(gpu_ids)
                else "eligible"
            )
            candidates.append(
                {
                    "node_id": node.node_id,
                    "online": node.online,
                    "cpu_free": cpu_free,
                    "memory_free_mib": mem_free,
                    "gpu_uuids_free": gpu_ids,
                    "reason": reason,
                }
            )
            if reason == "eligible" and chosen is None:
                chosen, chosen_gpus = node, gpu_ids[: request.gpu_count]
        return PlacementDecision(
            node_id=chosen.node_id if chosen else None,
            gpu_uuids=chosen_gpus,
            reason="First eligible node"
            if chosen
            else (
                "No registered nodes"
                if not candidates
                else "No eligible node: " + ", ".join(sorted({c["reason"] for c in candidates}))
            ),
            candidates=candidates,
            policy=self.version,
        )
