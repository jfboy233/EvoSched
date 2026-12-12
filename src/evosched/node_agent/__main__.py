import argparse
import logging
import os
import re
import socket
from pathlib import Path

from evosched.node_agent.agent import NodeAgent
from evosched.node_agent.client import ControlClient
from evosched.node_agent.collector import MockCollector, NvidiaCollector
from evosched.node_agent.executor import DockerExecutor, MockExecutor


def main():
    parser = argparse.ArgumentParser(description="EvoSched Node Agent")
    parser.add_argument("--url", default=os.getenv("EVOSCHED_CONTROL_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--node-id", default=os.getenv("EVOSCHED_NODE_ID") or socket.gethostname())
    parser.add_argument("--name", default=None)
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--executor", choices=["docker", "mock"], default="docker")
    parser.add_argument("--interval", type=float, default=3)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--mock-gpus", type=int, default=1)
    parser.add_argument("--mock-seconds", type=float, default=3)
    parser.add_argument("--idle-memory-mib", type=int, default=256)
    parser.add_argument("--allow-task-network", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", args.node_id):
        parser.error("Invalid node ID")
    if args.interval <= 0 or not 1 <= args.workers <= 128 or not 0 <= args.mock_gpus <= 128:
        parser.error("Invalid interval, workers or mock GPU count")
    if args.mock_seconds < 0 or args.idle_memory_mib < 0:
        parser.error("Invalid mock seconds or GPU idle threshold")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.executor == "mock":
        collector, executor = MockCollector(args.node_id, args.mock_gpus), MockExecutor(args.mock_seconds)
    else:
        collector, executor = (
            NvidiaCollector(args.idle_memory_mib),
            DockerExecutor(allow_network=args.allow_task_network),
        )
    data_dir = Path(args.data_dir or Path("agent-data") / args.node_id).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    # A single local agent owns this node's durable execution directory.
    lock = (data_dir / ".agent.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            if lock.read(1) == b"":
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        parser.error("Another agent is using this node data directory")
    client = ControlClient(args.url, os.getenv("EVOSCHED_NODE_TOKEN"))
    agent = NodeAgent(
        args.node_id,
        args.name or args.node_id,
        client,
        collector,
        executor,
        data_dir,
        args.interval,
        args.workers,
    )
    try:
        logging.info("Node %s started with %s executor; control=%s", args.node_id, args.executor, args.url)
        agent.run()
    except KeyboardInterrupt:
        agent.stop()
    finally:
        client.close()
        lock.close()


if __name__ == "__main__":
    main()
