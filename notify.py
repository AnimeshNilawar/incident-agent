"""Discord incoming webhook. One message per incident."""

import json
import os

import requests

from models import Evidence, Incident, IncidentSummary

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
                "value": f"`{d.revision}` at {d.created_at:%H:%M} UTC "
                f"({d.minutes_before} min before) · `{d.commit_sha or 'sha?'}`",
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
    requests.post(url, json=body, timeout=15).raise_for_status()


def _icon(status: str) -> str:
    return "🟢" if status == "resolved" else "🔴"
