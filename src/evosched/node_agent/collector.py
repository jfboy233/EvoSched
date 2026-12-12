import csv
import logging
import subprocess
from typing import Protocol

import psutil

from evosched.sdk.models import GPUInfo, ResourceSnapshot

log = logging.getLogger(__name__)
MIB = 1024 * 1024


class ResourceCollector(Protocol):
    def collect(self) -> ResourceSnapshot: ...


def host_snapshot(gpus: list[GPUInfo]) -> ResourceSnapshot:
    memory = psutil.virtual_memory()
    return ResourceSnapshot(
        cpu_total_cores=psutil.cpu_count(logical=True) or 1,
        cpu_percent=psutil.cpu_percent(),
        memory_total_mib=memory.total // MIB,
        memory_available_mib=memory.available // MIB,
        gpus=gpus,
    )


class NvidiaCollector:
    def __init__(self, idle_memory_mib: int = 256):
        self.idle_memory_mib = idle_memory_mib

    def collect(self) -> ResourceSnapshot:
        gpus = []
        try:
            result = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=uuid,name,memory.total,memory.used,utilization.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=4,
                check=True,
            )
            for row in csv.reader(result.stdout.splitlines(), skipinitialspace=True):
                if len(row) != 5:
                    continue
                uuid, name, total, used, util = (value.strip() for value in row)
                try:
                    used_mib = int(used)
                    utilization = None if not util.isdigit() else float(util)
                    gpus.append(
                        GPUInfo(
                            uuid=uuid,
                            name=name,
                            memory_total_mib=int(total),
                            memory_used_mib=used_mib,
                            utilization_percent=utilization,
                            allocatable=used_mib <= self.idle_memory_mib,
                        )
                    )
                except ValueError:
                    log.warning("Skipping GPU with unavailable memory counters: %s", uuid)
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("GPU query unavailable: %s", exc)
        return host_snapshot(gpus)


class MockCollector:
    def __init__(self, node_id: str, num_gpus: int = 1):
        self.gpus = [
            GPUInfo(
                uuid=f"MOCK-{node_id}-{i}",
                name=f"Simulated GPU {i}",
                memory_total_mib=8192,
                memory_used_mib=0,
                utilization_percent=0,
                allocatable=True,
            )
            for i in range(num_gpus)
        ]

    def collect(self) -> ResourceSnapshot:
        return host_snapshot(self.gpus)
