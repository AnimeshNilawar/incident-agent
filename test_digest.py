"""Self-check for the two pieces that can actually be wrong: clustering and routing.

    python test_digest.py
"""

from alert import parse_grafana, resolve_service
from digest import cluster_logs

LOGS = [
    'ERROR 2026-11-15T19:31:02Z request 3f2a1b9c-1111-2222-3333-444455556666 failed: '
    "context deadline exceeded calling payments-db:5432 after 30000ms",
    'ERROR 2026-11-15T19:31:44Z request 9c8d7e6f-aaaa-bbbb-cccc-ddddeeeeffff failed: '
    "context deadline exceeded calling payments-db:5432 after 30000ms",
    "ERROR 2026-11-15T19:32:10Z POST /v1/checkout returned 500 in 41 ms",
    "WARN 2026-11-15T19:32:11Z retry budget exhausted for pool payments",
]

GRAFANA = {
    "status": "firing",
    "groupKey": "{}:{alertname=\"Backend 5xx Requests/sec\"}",
    "title": "Backend 5xx Requests/sec",
    "alerts": [
        {
            "status": "firing",
            "labels": {"alertname": "Backend 5xx Requests/sec"},
            "annotations": {"summary": "5xx above 1%"},
            "startsAt": "2026-11-15T19:30:00Z",
            "fingerprint": "abc123",
            "generatorURL": "https://valiantcantaloupe2479.grafana.net/alerting/abc",
        }
    ],
}


def test_clusters_collapse_ids():
    clusters = cluster_logs(LOGS)
    assert len(clusters) == 3, [c.signature for c in clusters]
    top = clusters[0]
    assert top.count == 2, top
    assert "payments-db" in top.signature
    assert "3f2a1b9c" in top.sample, "sample must keep the raw line"


def test_routing_by_title_fallback():
    # Grafana rules carry no `service` label today, so the title map must work.
    assert resolve_service(None, "Backend 5xx Requests/sec") == "micuppa-backend-india"
    assert resolve_service(None, "Micuppa API Latency - Warning Burn Rate") == "micuppa-backend-india"
    assert resolve_service("web-app", "whatever") == "web-app"
    assert resolve_service(None, "unknown rule") is None


def test_routing_by_label_and_alias():
    # SLO/test rules send `service_name: backend`, not a Cloud Run service name.
    assert resolve_service("backend", "unknown rule") == "micuppa-backend-india"
    assert resolve_service("frontend", "unknown rule") == "web-app"
    assert resolve_service("micuppa-backend-staging", "unknown") == "micuppa-backend-staging"


def test_service_name_label_is_used():
    payload = {
        "title": "Test alert - contact point",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "Test alert - contact point", "service_name": "backend"},
                "annotations": {},
                "startsAt": "2026-11-16T06:00:00Z",
                "fingerprint": "t1",
            }
        ],
    }
    assert parse_grafana(payload).service == "micuppa-backend-india"


def test_grafana_payload():
    incident = parse_grafana(GRAFANA)
    assert incident.service == "micuppa-backend-india"
    assert incident.status == "firing"
    assert incident.starts_at.year == 2026
    assert incident.links["grafana"].startswith("https://")


def test_authorise_accepts_header_bearer_and_basic():
    import base64
    import os

    os.environ["WEBHOOK_SECRET"] = "s3cret"
    import main

    basic = base64.b64encode(b"grafana-agent:s3cret").decode()
    main._authorise("s3cret", None)          # X-Webhook-Secret header
    main._authorise(None, f"Bearer s3cret")  # custom sender
    main._authorise(None, f"Basic {basic}")  # Grafana webhook contact point

    wrong = base64.b64encode(b"grafana-agent:nope").decode()
    for bad in ["s3cret2", f"Basic {wrong}", "Bearer nope", None]:
        try:
            main._authorise(None, bad)
        except Exception as exc:
            assert "bad secret" in str(exc), exc
        else:
            raise AssertionError(f"{bad!r} should have been rejected")


def test_stale_deploy_is_called_out_not_recent():
    from datetime import datetime, timezone

    from models import Deploy

    import notify

    now = datetime.now(timezone.utc)
    fresh = notify._deploy_field(
        Deploy(revision="rev-a", created_at=now, minutes_before=4, commit_sha="abc")
    )
    stale = notify._deploy_field(
        Deploy(revision="rev-b", created_at=now, minutes_before=721, commit_sha="def")
    )
    assert fresh["name"] == "Changed", fresh
    assert "not recent" not in fresh["value"], fresh
    assert stale["name"] == "Last deploy", stale
    assert "not recent" in stale["value"], stale
    assert "12h 1m" in stale["value"], stale


def test_posthog_templated_body():
    from alert import parse_posthog

    incident = parse_posthog(
        {
            "title": "Network Error",
            "service": "web-app",
            "status": "firing",
            "started_at": "2026-11-16T07:30:00Z",
            "value": "47",
            "description": "AxiosError on /success",
            "fingerprint": "1d70bce6",
            "url": "https://us.posthog.com/project/547934/error_tracking/x",
        }
    )
    assert incident.service == "web-app"
    assert incident.group_key == "posthog:1d70bce6"
    assert incident.starts_at.year == 2026
    assert incident.annotations["value"] == "47"
    assert incident.links["posthog"].startswith("https://")


def test_task_payload_round_trips():
    """The queue carries the Incident as JSON; nothing may be lost in the hop."""
    from datetime import datetime, timezone

    from models import Incident

    original = Incident(
        group_key="posthog:abc",
        source="posthog",
        title="PostHog frontend error",
        service="web-app",
        status="firing",
        starts_at=datetime(2026, 11, 16, 8, 49, 12, tzinfo=timezone.utc),
        links={"posthog": "https://x"},
        annotations={"value": "error"},
    )
    restored = Incident.model_validate_json(original.model_dump_json())
    assert restored == original


def test_task_runner_rejects_missing_oidc():
    import tasks

    try:
        tasks.verify(None)
    except Exception as exc:
        assert "OIDC" in str(exc), exc
    else:
        raise AssertionError("no token should be rejected")

    try:
        tasks.verify("Basic abc")
    except Exception as exc:
        assert "OIDC" in str(exc), exc
    else:
        raise AssertionError("non-bearer should be rejected")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok  {name}")
    print("\nall checks passed")
