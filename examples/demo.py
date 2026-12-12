"""Submit a full demo to a running EvoSched Control Plane (mock or real GPU)."""

import argparse
import os
import time
from pathlib import Path

import httpx


def checked(response: httpx.Response):
    response.raise_for_status()
    return response.json()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--executor", choices=["mock", "docker"], default="mock")
    parser.add_argument("--image", help="Real execution requires a compatible PyTorch CUDA image")
    parser.add_argument("--timeout", type=float, default=180)
    args = parser.parse_args()
    if args.executor == "docker" and not args.image:
        parser.error("--image is required for real Docker execution")
    reference = args.image or "example.invalid/evosched/simulated:0.0.1"
    token = os.getenv("EVOSCHED_API_TOKEN")
    with httpx.Client(
        base_url=args.url.rstrip("/") + "/api/v1/",
        headers={"Authorization": f"Bearer {token}"} if token else {},
        timeout=20,
        trust_env=False,
    ) as c:
        items = checked(c.get("images"))
        image = next((item for item in items if item["reference"] == reference), None)
        if image is None:
            image = checked(
                c.post(
                    "images",
                    json={
                        "name": "PyTorch demo" if args.executor == "docker" else "Simulation demo",
                        "reference": reference,
                        "description": "EvoSched v0.0.1 example",
                    },
                )
            )
        data = checked(c.post("files", files={"file": ("input.txt", b"EvoSched input data\n")}))
        inputs = [data["id"]]
        if args.executor == "docker":
            script = Path(__file__).with_name("pytorch_gpu.py")
            code = checked(c.post("files", files={"file": (script.name, script.read_bytes())}))
            inputs.append(code["id"])
            commands = [f"python /inputs/{code['id']}/{script.name}"] * 2
        else:
            commands = ["mock-success", "mock-fail"]
        jobs = [
            checked(
                c.post(
                    "jobs",
                    json={
                        "name": f"Demo {index + 1}: {'GPU' if args.executor == 'docker' else 'simulation'}",
                        "image_id": image["id"],
                        "command": command,
                        "input_file_ids": inputs,
                        "executor": args.executor,
                        "resources": {
                            "cpu_cores": 1,
                            "memory_mib": 1024 if args.executor == "docker" else 256,
                            "gpu_count": 1,
                        },
                    },
                )
            )
            for index, command in enumerate(commands)
        ]
        seen = {}
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            jobs = [checked(c.get(f"jobs/{job['id']}")) for job in jobs]
            for job in jobs:
                if seen.get(job["id"]) != job["status"]:
                    print(job["name"], job["status"], job["node_id"], job["queue_reason"] or "", flush=True)
                    seen[job["id"]] = job["status"]
            if all(j["status"] in ("succeeded", "failed") for j in jobs):
                break
            time.sleep(0.5)
        else:
            raise SystemExit("Timed out waiting for jobs; check the dashboard/node.")
        for job in jobs:
            print("\n", job["name"], job["status"], job["error"] or "", sep=" | ")
            print(c.get(f"jobs/{job['id']}/logs").text)
            for output in checked(c.get(f"jobs/{job['id']}/outputs")):
                print("Output:", output["name"], f"{args.url}/api/v1/files/{output['id']}")
        print(
            "Node reservations:", [(n["node_id"], n["reserved_gpu_uuids"]) for n in checked(c.get("nodes"))]
        )
        expected = ["succeeded", "failed"] if args.executor == "mock" else ["succeeded", "succeeded"]
        if [j["status"] for j in jobs] != expected:
            raise SystemExit("Unexpected task results")


if __name__ == "__main__":
    main()
