"""Cloud Tasks handoff.

Cloud Run's default CPU throttling stops work after the response is sent, so the
collectors and the LLM call cannot run in a BackgroundTask on the free tier. The
webhooks now only enqueue; Cloud Tasks calls POST /task/run, where CPU is
guaranteed for the life of the request.

Cost: Cloud Tasks has 1M free operations/month. At a few dozen incidents that is
zero, and Cloud Run stays at min-instances=0 with default throttling.
"""

import os

from fastapi import HTTPException

from models import Incident


def _config() -> dict:
    return {
        "project": os.getenv("GCP_PROJECT", "micuppa"),
        "region": os.getenv("GCP_REGION", "asia-south1"),
        "queue": os.environ["TASKS_QUEUE"],
        "service_url": os.environ["SERVICE_URL"].rstrip("/"),
        "sa_email": os.environ["TASKS_SA_EMAIL"],
    }


def enqueue(incident: Incident) -> None:
    """Raise on failure so the webhook returns 500 and the sender retries."""
    from google.cloud import tasks_v2

    cfg = _config()
    client = tasks_v2.CloudTasksClient()
    client.create_task(
        request={
            "parent": client.queue_path(cfg["project"], cfg["region"], cfg["queue"]),
            "task": {
                "http_request": {
                    "http_method": tasks_v2.HttpMethod.POST,
                    "url": f"{cfg['service_url']}/task/run",
                    "headers": {"Content-Type": "application/json"},
                    "body": incident.model_dump_json().encode("utf-8"),
                    "oidc_token": {
                        "service_account_email": cfg["sa_email"],
                        "audience": cfg["service_url"],
                    },
                }
            },
        }
    )


def verify(authorization: str | None) -> None:
    """Cloud Tasks attaches an OIDC token; /task/run is not protected by the webhook secret."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing OIDC token")

    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    audience = os.getenv("SERVICE_URL")
    if not audience:
        raise HTTPException(status_code=503, detail="SERVICE_URL is not configured")
    audience = audience.rstrip("/")
    try:
        claims = id_token.verify_oauth2_token(
            authorization[7:].strip(), google_requests.Request(), audience=audience
        )
    except Exception as exc:
        raise HTTPException(status_code=401, detail=f"bad OIDC token: {type(exc).__name__}")

    expected = os.getenv("TASKS_SA_EMAIL")
    if expected and claims.get("email") != expected:
        raise HTTPException(status_code=403, detail="unexpected caller")


def depth() -> int | None:
    """Queue depth for /healthz. A stuck backlog is otherwise invisible from Grafana's side."""
    try:
        from google.cloud import tasks_v2

        cfg = _config()
        client = tasks_v2.CloudTasksClient()
        parent = client.queue_path(cfg["project"], cfg["region"], cfg["queue"])
        return sum(1 for _ in client.list_tasks(request={"parent": parent, "page_size": 100}))
    except Exception:
        return None
