"""Discord incoming webhook. One message per incident."""

import json
import os

import requests

from models import Evidence, Incident, IncidentSummary
from tz import to_display

COLOURS = {"firing": 0xE74C3C, "resolved": 0x2ECC71}
CONFIDENCE = {"low": "⚠️ low", "medium": "⚠️ medium", "high": "✅ high"}


def post(incident: Incident, summary: IncidentSummary, evidence: Evidence) -> None:
    url = os.getenv("DISCORD_WEBHOOK_URL")
    fields = [
        {"name": "Impact", "value": summary.impact[:1000] or "-", "inline": False},
        {
            "name": "Observed",
            "value": "\n".join(f"• {o}" for o in summary.observed)[:1000] or "-",
            "inline": False,
        },
        {
            "name": "Hypothesis",
            "value": f"{summary.hypothesis[:900]}\n_confidence: {CONFIDENCE[summary.confidence]}_",
            "inline": False,
        },
        {
            "name": "Next steps",
            "value": "\n".join(f"{i}. {s}" for i, s in enumerate(summary.next_steps, 1))[:1000]
            or "-",
            "inline": False,
        },
    ]
    if evidence.deploy:
        d = evidence.deploy
        fields.insert(
            0,
            {
                "name": "Changed",
                "value": f"`{d.revision}` at {to_display(d.created_at)} "
                f"({d.minutes_before} min before the alert) · `{d.commit_sha or 'sha?'}`",
                "inline": False,
            },
        )
    fields.insert(
        0,
        {
            "name": "Started",
            "value": to_display(incident.starts_at),
            "inline": False,
        },
    )
    if evidence.suppressed:
        fields.append(
            {
                "name": "Filtered",
                "value": f"{evidence.suppressed} telemetry/export log lines suppressed as noise",
                "inline": False,
            }
        )
    if evidence.failures:
        fields.append(
            {"name": "Gaps", "value": ", ".join(evidence.failures)[:1000], "inline": False}
        )

    body = {
        "embeds": [
            {
                "title": f"{_icon(incident.status)} {incident.service or '?'} — {summary.headline}"[:250],
                "url": incident.links.get("grafana") or incident.links.get("posthog") or "",
                "color": COLOURS[incident.status],
                "fields": fields[:25],
                "footer": {"text": f"{incident.source} · {incident.group_key}"[:200]},
            }
        ]
    }
    if os.getenv("DRY_RUN") == "1":
        # Lets the whole pipeline run with no Discord webhook and no creds.
        print(json.dumps(body, indent=2, default=str))
        return
    if not url:
        raise RuntimeError("DISCORD_WEBHOOK_URL is not set")
    # wait=true makes Discord return the created message, so a bad webhook or a
    # malformed embed raises here instead of vanishing.
    response = requests.post(url, params={"wait": "true"}, json=body, timeout=15)
    response.raise_for_status()
    print(f"discord: posted message {response.json().get('id')}", flush=True)


def _icon(status: str) -> str:
    return "🟢" if status == "resolved" else "🔴"
