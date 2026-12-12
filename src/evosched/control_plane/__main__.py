import argparse
import os

import uvicorn

from evosched.control_plane.api import create_app


def main():
    parser = argparse.ArgumentParser(description="EvoSched Control Plane")
    parser.add_argument("--host", default=os.getenv("EVOSCHED_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("EVOSCHED_PORT", "8000")))
    parser.add_argument("--data-dir", default=os.getenv("EVOSCHED_DATA_DIR", "data"))
    parser.add_argument("--offline-after", type=float, default=15)
    parser.add_argument("--web-dir", default=os.getenv("EVOSCHED_WEB_DIR"))
    args = parser.parse_args()
    api_token = os.getenv("EVOSCHED_API_TOKEN")
    node_token = os.getenv("EVOSCHED_NODE_TOKEN")
    if args.host not in ("127.0.0.1", "localhost", "::1") and not (api_token and node_token):
        parser.error("Non-localhost binding requires EVOSCHED_API_TOKEN and EVOSCHED_NODE_TOKEN")
    if api_token and api_token == node_token:
        parser.error("User and node tokens must be different")
    if args.offline_after <= 0:
        parser.error("offline-after must be positive")
    uvicorn.run(
        create_app(
            args.data_dir,
            api_token=api_token,
            node_token=node_token,
            offline_after=args.offline_after,
            web_dir=args.web_dir,
        ),
        host=args.host,
        port=args.port,
    )


if __name__ == "__main__":
    main()
