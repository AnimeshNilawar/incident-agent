"""Normalise Grafana and PostHog webhooks into one Incident shape."""

import os
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import yaml

from models import Incident


@lru_cache(maxsize=1)
def registry() -> dict:
    path = Path(os.getenv("SERVICES_FILE", Path(__file__).parent / "services.yaml"))
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def resolve_service(hint: str | None, title: str) -> str | None:
    """Label wins; alert title is the fallback (Grafana rules carry no service label)."""
    reg = registry()
    services = reg["services"]
    if hint:
        if hint in services:
            return hint
        alias = reg.get("aliases", {}).get(hint)
        if alias in services:
            return alias
    return reg.get("alert_map", {}).get(title)


def _when(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_grafana(payload: dict) -> Incident:
    alerts = payload.get("alerts") or []
    first = alerts[0] if alerts else {}
    labels = first.get("labels") or {}
    title = payload.get("title") or labels.get("alertname") or "Grafana alert"

    links = {}
    if first.get("generatorURL"):
        links["grafana"] = first["generatorURL"]
    elif payload.get("externalURL"):
        links["grafana"] = payload["externalURL"]

    return Incident(
        group_key=payload.get("groupKey") or first.get("fingerprint") or title,
        source="grafana",
        title=title,
        # `service` is our convention; `service_name` is what Grafana's SLO/test
        # rules actually emit today.
        service=resolve_service(labels.get("service") or labels.get("service_name"), title),
        status="resolved" if str(payload.get("status", "")).lower() == "resolved" else "firing",
        starts_at=_when(first.get("startsAt")),
        links=links,
        annotations={k: str(v) for k, v in (first.get("annotations") or {}).items()},
    )


def parse_posthog(payload: dict) -> Incident:
    """PostHog alert payloads vary by destination; read defensively.

    shortcut: shape guessed, verify one real delivery and tighten these keys.
    """
    name = (
        payload.get("alert_name")
        or payload.get("name")
        or payload.get("insight_name")
        or payload.get("alert", {}).get("name")
        or "PostHog alert"
    )
    url = payload.get("insight_url") or payload.get("url") or ""

    return Incident(
        group_key=f"posthog:{payload.get('alert_id') or name}",
        source="posthog",
        title=name,
        service=resolve_service(
            payload.get("service") or payload.get("service_name"), name
        )
        or "web-app",
        status="resolved" if str(payload.get("status", "")).lower() == "resolved" else "firing",
        starts_at=_when(payload.get("created_at")),
        links={"posthog": url} if url else {},
        annotations={"value": str(payload.get("value", ""))},
    )
