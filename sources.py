"""The three lookups. Every one fails soft: a dead collector must not kill the summary."""

import json
import os
import time
from datetime import datetime, timedelta, timezone

import requests

from digest import cluster_logs
from models import Deploy, Evidence, LogCluster

PROJECT = os.getenv("GCP_PROJECT", "micuppa")

FRONTEND_ERROR_METRIC = "custom.googleapis.com/micuppa/frontend_exceptions_30m"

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

# How far back to look when deciding whether ingestion is alive at all. Must be
# much longer than the incident window on a low-traffic site.
INGESTION_PROBE_MINUTES = int(os.getenv("POSTHOG_INGESTION_PROBE_MINUTES", "360"))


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


class NoEventsIngested(RuntimeError):
    """PostHog has nothing at all in the window — silent, not 'all clear'."""


def _hours(minutes: int) -> str:
    return f"{minutes / 60:.0f}h" if minutes >= 60 else f"{minutes} min"


def posthog_exceptions(since_minutes: int = 30) -> list[dict]:
    """PostHog Cloud Query API.

    d.micuppa.com proxies the whole API, so queries work through it too. Needs a
    personal API key (phx_...), not the public phc_... project token.

    PostHog stores exceptions as ARRAYS (`$exception_types`, `$exception_values`,
    `$exception_list`), not the `$exception_type`/`$exception_message` scalars —
    those read back as null. Verified against project 547934 on 2026-11-16.
    """
    host = os.environ.get("POSTHOG_HOST", "https://us.posthog.com").rstrip("/")
    key = os.environ["POSTHOG_API_KEY"]
    project = os.environ["POSTHOG_PROJECT_ID"]
    query = (
        "SELECT properties.$pathname AS page, "
        "properties.$exception_types[1] AS type, "
        "properties.$exception_values[1] AS message, "
        "count() AS n, min(timestamp) AS first, max(timestamp) AS last "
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
    if not rows:
        # Zero exceptions can mean "frontend is fine" OR "nothing is arriving".
        # Distinguish them over a longer window than the incident window: this
        # site is low-traffic, so 30 quiet minutes is normal, not an outage.
        total = _posthog_count(host, project, key, INGESTION_PROBE_MINUTES)
        if total == 0:
            raise NoEventsIngested(
                f"posthog: 0 events in the last {_hours(INGESTION_PROBE_MINUTES)} "
                f"(ingestion looks down - frontend errors cannot be ruled out)"
            )
        return []
    names = ("page", "type", "message", "count", "first", "last")
    out = []
    for row in rows:
        row = dict(zip(names, row))
        # Some messages embed whole config blobs; keep the prompt affordable.
        row["message"] = (row.get("message") or "")[:300]
        out.append(row)
    return out


def _posthog_count(host: str, project: str, key: str, since_minutes: int) -> int:
    query = (
        "SELECT count() AS n FROM events "
        f"WHERE timestamp > now() - interval {int(since_minutes)} minute"
    )
    response = requests.post(
        f"{host}/api/projects/{project}/query/",
        headers={"Authorization": f"Bearer {key}"},
        json={"query": {"kind": "HogQLQuery", "query": query}},
        timeout=20,
    )
    response.raise_for_status()
    results = response.json().get("results") or [[0]]
    return int(results[0][0] or 0)


def publish_frontend_metric(count: int) -> None:
    """Publish the frontend exception count as a Cloud Monitoring gauge.

    Grafana can then alert on it through the stackdriver datasource, which is a
    path we know evaluates correctly. (Querying PostHog from Grafana would need
    an Infinity datasource, and the API token here lacks datasources:create.)
    """
    from google.api import metric_pb2
    from google.cloud import monitoring_v3

    client = monitoring_v3.MetricServiceClient()
    project = f"projects/{PROJECT}"
    descriptor = metric_pb2.MetricDescriptor(
        type=FRONTEND_ERROR_METRIC,
        metric_kind=metric_pb2.MetricDescriptor.GAUGE,
        value_type=metric_pb2.MetricDescriptor.INT64,
        description="Number of frontend $exception events in the last 30 minutes.",
    )
    try:
        client.create_metric_descriptor(name=project, metric_descriptor=descriptor)
    except Exception:
        pass  # already exists; creation is not idempotent

    series = monitoring_v3.TimeSeries()
    series.metric.type = FRONTEND_ERROR_METRIC
    series.resource.type = "global"
    series.resource.labels["project_id"] = PROJECT
    series.points = [
        monitoring_v3.Point(
            interval=monitoring_v3.TimeInterval(end_time={"seconds": int(time.time())}),
            value={"int64_value": int(count)},
        )
    ]
    client.create_time_series(name=project, time_series=[series])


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
            try:
                publish_frontend_metric(
                    sum(int(r.get("count") or 0) for r in evidence.frontend)
                )
            except Exception as exc:
                evidence.failures.append(f"metric write: {type(exc).__name__}")
        except NoEventsIngested as exc:
            evidence.failures.append(str(exc))
        except Exception as exc:
            evidence.failures.append(f"posthog: {type(exc).__name__}")

    return evidence


def _epoch(ts) -> float:
    return ts.timestamp() if hasattr(ts, "timestamp") else ts.ToDatetime().timestamp()


def _dt(ts) -> datetime:
    return ts if isinstance(ts, datetime) else ts.ToDatetime()
