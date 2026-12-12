"""Run the Control Plane and one Node Agent as separate local processes."""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executor", choices=["mock", "docker"], default="mock")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data-dir", default="data/local")
    parser.add_argument("--mock-seconds", type=float, default=4)
    args = parser.parse_args()
    root = Path(args.data_dir).resolve()
    env = os.environ.copy()
    url = f"http://127.0.0.1:{args.port}"
    control = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "evosched.control_plane",
            "--port",
            str(args.port),
            "--data-dir",
            str(root / "control"),
        ],
        env=env,
    )
    agent = None
    try:
        time.sleep(0.8)
        if control.poll() is not None:
            raise SystemExit("Control Plane exited. Check whether the port is already in use.")
        agent = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "evosched.node_agent",
                "--url",
                url,
                "--node-id",
                f"local-{args.executor}",
                "--data-dir",
                str(root / "agent"),
                "--executor",
                args.executor,
                "--mock-seconds",
                str(args.mock_seconds),
            ],
            env=env,
        )
        print(f"\nEvoSched dashboard: {url} ({args.executor} executor)\n", flush=True)
        while control.poll() is None and agent.poll() is None:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for proc in (agent, control):
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


if __name__ == "__main__":
    main()
