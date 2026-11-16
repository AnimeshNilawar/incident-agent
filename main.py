"""Webhook receiver. Two endpoints, both ack immediately and work in the background.

Run locally:  uvicorn main:app --port 8080
"""

import hmac
import os
import time
from contextlib import asynccontextmanager

import config  # noqa: F401  (loads .env before anything reads os.environ)
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request

import notify
from alert import parse_grafana, parse_posthog
from models import Incident
from sources import collect
from summarize import summarize

# shortcut: in-process cooldown, so Cloud Run must stay at max-instances=1.
# Move to Firestore keyed on group_key when you scale out.
_SEEN: dict[str, float] = {}
COOLDOWN_SECONDS = int(os.getenv("COOLDOWN_SECONDS", "1800"))


@asynccontextmanager
async def lifespan(_: FastAPI):
    if os.getenv("DRY_RUN") != "1" and not os.getenv("DISCORD_WEBHOOK_URL"):
        raise RuntimeError("DISCORD_WEBHOOK_URL is not set")
    yield


app = FastAPI(title="micuppa incident agent", lifespan=lifespan)


def _authorise(secret: str | None) -> None:
    expected = os.environ["WEBHOOK_SECRET"]
    if not secret or not hmac.compare_digest(secret, expected):
        raise HTTPException(status_code=401, detail="bad secret")


def _throttled(group_key: str) -> bool:
    now = time.time()
    _SEEN.update({k: v for k, v in _SEEN.items() if now - v < COOLDOWN_SECONDS})
    if group_key in _SEEN:
        return True
    _SEEN[group_key] = now
    return False


def handle(incident: Incident) -> None:
    if incident.status == "resolved":
        evidence = collect(incident.service or "", incident.source, incident.starts_at)
        notify.post(incident, summarize(incident, evidence), evidence)
        return
    if _throttled(incident.group_key):
        return
    evidence = collect(incident.service or "", incident.source, incident.starts_at)
    notify.post(incident, summarize(incident, evidence), evidence)


async def _raw(request: Request) -> dict:
    """DEBUG_RAW=1 prints the untouched webhook body so a new sender can be verified."""
    raw = await request.body()
    if os.getenv("DEBUG_RAW") == "1":
        print("RAW WEBHOOK:", raw.decode("utf-8", "replace"))
    payload = await request.json() if raw else {}
    return payload


@app.post("/api/v1/webhooks/grafana", include_in_schema=False)
@app.post("/hook/grafana")
async def grafana(
    request: Request,
    background: BackgroundTasks,
    x_webhook_secret: str | None = Header(default=None),
):
    _authorise(x_webhook_secret)
    incident = parse_grafana(await _raw(request))
    background.add_task(handle, incident)
    return {"ok": True, "service": incident.service}


@app.post("/hook/posthog")
async def posthog(
    request: Request,
    background: BackgroundTasks,
    x_webhook_secret: str | None = Header(default=None),
):
    _authorise(x_webhook_secret)
    incident = parse_posthog(await _raw(request))
    background.add_task(handle, incident)
    return {"ok": True, "service": incident.service}


@app.get("/healthz")
async def healthz():
    return {"ok": True}
