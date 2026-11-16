"""Preview the Discord message with zero credentials:  python simulate.py

Collectors fail (no GCP creds, no PostHog key) and are reported as gaps; the
summary falls back to deterministic text. This shows the message shape, not the
final quality — quality needs the real keys.
"""

import os

os.environ.setdefault("DRY_RUN", "1")
os.environ.setdefault("WEBHOOK_SECRET", "unused")

from alert import parse_grafana  # noqa: E402
from main import handle  # noqa: E402

PAYLOAD = {
    "status": "firing",
    "groupKey": '{}:{alertname="Backend 5xx Requests/sec"}',
    "title": "Backend 5xx Requests/sec",
    "alerts": [
        {
            "status": "firing",
            "labels": {
                "alertname": "Backend 5xx Requests/sec",
                "grafana_folder": "Micuppa Production",
                "resource.label.project_id": "micuppa",
                "resource.type": "cloud_run_revision",
            },
            "annotations": {
                "summary": "Backend is returning 5xx responses.",
                "description": "The Micuppa backend has returned one or more HTTP 5xx responses.",
            },
            "startsAt": "2026-11-15T19:30:00Z",
            "fingerprint": "abc123",
            "generatorURL": "https://valiantcantaloupe2479.grafana.net/alerting/abc",
        }
    ],
}

handle(parse_grafana(PAYLOAD))
