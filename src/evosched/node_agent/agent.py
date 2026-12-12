import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import httpx

from evosched.node_agent.client import ControlClient
from evosched.node_agent.collector import ResourceCollector
from evosched.node_agent.executor import Executor
from evosched.node_agent.runner import TaskRunner
from evosched.sdk.models import NodeReport

log = logging.getLogger(__name__)


class NodeAgent:
    def __init__(
        self,
        node_id: str,
        name: str,
        client: ControlClient,
        collector: ResourceCollector,
        executor: Executor,
        data_dir: Path,
        interval: float = 3,
        workers: int = 4,
    ):
        self.node_id = node_id
        self.name = name
        self.client = client
        self.collector = collector
        self.executor = executor
        self.interval = interval
        self.workers = workers
        self.runner = TaskRunner(client, executor, data_dir)
        self.stop_event = threading.Event()

    def stop(self):
        self.stop_event.set()

    def run(self):
        running: dict[str, Future] = {}
        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="workload") as pool:
            while not self.stop_event.is_set():
                for alloc, task in list(running.items()):
                    if task.done():
                        try:
                            task.result()
                        except Exception as exc:
                            log.warning("Allocation %s will be reconciled on next poll: %s", alloc, exc)
                        del running[alloc]
                try:
                    ready, error = self.executor.ready()
                    report = NodeReport(
                        node_id=self.node_id,
                        name=self.name,
                        executor=self.executor.mode,
                        resources=self.collector.collect(),
                        ready=ready,
                        error=error,
                    )
                    self.client.heartbeat(report)
                    for spec in self.client.assignments(self.node_id):
                        if len(running) >= self.workers:
                            break
                        if spec.allocation_id not in running:
                            running[spec.allocation_id] = pool.submit(self.runner.run, spec)
                except httpx.HTTPError as exc:
                    log.warning("Control plane unavailable: %s", exc)
                except Exception:
                    log.exception("Agent polling failed")
                self.stop_event.wait(self.interval)
