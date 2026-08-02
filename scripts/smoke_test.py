"""Run a full local PrivateGPT startup and health check."""

import logging

from fastapi.testclient import TestClient


def main() -> None:
    logging.disable(logging.CRITICAL)

    from private_gpt.main import app

    with TestClient(app) as client:
        response = client.get("/health")

    if response.status_code != 200 or response.json() != {"status": "ok"}:
        raise RuntimeError(
            f"PrivateGPT health check failed: {response.status_code} {response.text}"
        )

    print("PrivateGPT 启动成功: GET /health -> 200 {'status': 'ok'}")


if __name__ == "__main__":
    main()
