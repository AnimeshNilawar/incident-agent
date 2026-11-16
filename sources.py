"""The three lookups. Every one fails soft: a dead collector must not kill the summary."""

import json
import os
from datetime import datetime, timedelta, timezone

import requests

from digest import cluster_logs
from models import Deploy, Evidence, LogCluster

PROJECT = os.getenv("GCP_PROJECT", "micuppa")

# Observed in production on 2026-11-16: the only ERROR lines for a 5xx alert were
# OpenTelemetry exporter retries. Those are telemetry noise, not user-facing
# failures, and they crowd out the real ones. Suppressed lines are counted so the
# summary can say they were dropped.
NOISE = [
    p
    for p in os.getenv(
        "LOG_NOISE_PATTERNS", "io.opentelemetry|OpenTelemetry|otel exporter|InterruptedIOException"
    ).split("|")
    if p
]


def cloudrun_logs(gcp_service: str, at: datetime | None, limit: int = 500) -> tuple[list[LogCluster], int]:
    from google.cloud import logging as gcl

    start = (at or datetime.now(timezone.utc)) - timedelta(minutes=15)
    query = (
        'resource.type="cloud_run_revision" '
        f'resource.labels.service_name="{gcp_service}" '
        "severity>=ERROR "
        f'timestamp>="{start.isoformat()}"'
    )
    client = gcl.Client(project=PROJECT)
    texts = []
    for entry in client.list_entries(filter_=query, max_results=limit):
        payload = entry.payload
        texts.append(payload if isinstance(payload, str) else json.dumps(payload, default=str))

    kept = [t for t in texts if not any(n.lower() in t.lower() for n in NOISE)]
    return cluster_logs(kept), len(texts) - len(kept)


def latest_deploy(gcp_service: str, region: str, at: datetime | None) -> Deploy | None:
    """Cloud Run revisions carry a `commit-sha` label from the Cloud Build deploy."""
    from google.cloud import run_v2

    client = run_v2.RevisionsClient()
    parent = f"projects/{PROJECT}/locations/{region}/services/{gcp_service}"
    revisions = list(client.list_revisions(request={"parent": parent}))
    if not revisions:
        return None
    newest = max(revisions, key=lambda r: _epoch(r.create_time))
    created = _dt(newest.create_time)
    minutes = None
    if at:
        minutes = int((at - created).total_seconds() // 60)
    return Deploy(
        revision=newest.name.rsplit("/", 1)[-1],
        created_at=created,
        commit_sha=(newest.labels or {}).get("commit-sha"),
        minutes_before=minutes,
    )


def posthog_exceptions(since_minutes: int = 30) -> list[dict]:
    """PostHog Cloud Query API.

    d.micuppa.com only proxies the ingest endpoint; the Query API must go to the
    real cloud host (us.posthog.com or eu.posthog.com). Needs a personal API key
    (phx_...), not the public phc_... project token.
    """
    host = os.environ.get("POSTHOG_API_HOST", "https://us.posthog.com").rstrip("/")
    key = os.environ["POSTHOG_API_KEY"]
    project = os.environ["POSTHOG_PROJECT_ID"]
    query = (
        "SELECT properties.$current_url AS page, "
        "properties.$exception_type AS type, "
        "properties.$exception_message AS msg, count() AS n, "
        "min(timestamp) AS first, max(timestamp) AS last "
        "FROM events WHERE event = '$exception' "
        f"AND timestamp > now() - interval {int(since_minutes)} minute "
        "GROUP BY 1,2,3 ORDER BY n DESC LIMIT 25"
    )
    response = requests.post(
        f"{host}/api/projects/{project}/query/",
        headers={"Authorization": f"Bearer {key}"},
        json={"query": {"kind": "HogQLQuery", "query": query}},
        timeout=20,
    )
    response.raise_for_status()
    rows = response.json().get("results") or []
    names = ("page", "type", "message", "count", "first", "last")
    return [dict(zip(names, row)) for row in rows]


def collect(service: str, source: str, at: datetime | None) -> Evidence:
    """Run what applies to this incident; record failures instead of raising."""
    from alert import registry

    entry = registry()["services"].get(service or "", {})
    gcp_service = entry.get("gcp_service")
    evidence = Evidence()

    if gcp_service:
        try:
            evidence.logs, evidence.suppressed = cloudrun_logs(gcp_service, at)
        except Exception as exc:
            evidence.failures.append(f"cloud logging: {type(exc).__name__}")
        try:
            evidence.deploy = latest_deploy(gcp_service, entry.get("region", "asia-south1"), at)
        except Exception as exc:
            evidence.failures.append(f"cloud run revisions: {type(exc).__name__}")

    if entry.get("source") == "posthog" or source == "posthog":
        try:
            evidence.frontend = posthog_exceptions()
        except Exception as exc:
            evidence.failures.append(f"posthog: {type(exc).__name__}")

    return evidence


def _epoch(ts) -> float:
    return ts.timestamp() if hasattr(ts, "timestamp") else ts.ToDatetime().timestamp()


def _dt(ts) -> datetime:
    return ts if isinstance(ts, datetime) else ts.ToDatetime()
