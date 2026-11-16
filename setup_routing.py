"""Point every Micuppa rule at the incident agent, once.

Creates (or updates) the `incident-agent` webhook contact point and adds a
child route to the notification policy for the Micuppa folders only — the
root receiver is left alone so the hundreds of Grafana Cloud / Asserts rules
do not start posting to Discord.

    python setup_routing.py --url https://<your-ngrok-domain>/api/v1/webhooks/grafana

Safe to re-run: the contact point is matched by name, and the route is replaced,
not appended. Prints the policy tree before and after.
"""

import argparse
import json
import os
import sys
from pathlib import Path

import config  # noqa: F401  (loads .env)
import requests

BASE = os.environ["GRAFANA_URL"].rstrip("/")
HEADERS = {
    "Authorization": f"Bearer {os.environ['GRAFANA_TOKEN']}",
    "Content-Type": "application/json",
    "Accept": "application/json",
    "X-Disable-Provenance": "true",
}

CP_NAME = "incident-agent"
# Folder titles, not UIDs: `grafana_folder` matching in Grafana is title-based.
FOLDERS = "Micuppa Production|Grafana SLO|Prod-eng"


def api(method: str, path: str, payload=None):
    response = requests.request(method, BASE + path, headers=HEADERS, json=payload, timeout=30)
    if not response.ok:
        print(f"\nERROR {response.status_code} {method} {path}\n{response.text}", file=sys.stderr)
        response.raise_for_status()
    return response.json() if response.text else None


def upsert_contact_point(url: str, secret: str) -> str:
    # The secret goes in `settings.password`, not `secureSettings` — Grafana
    # silently drops secureSettings here and stores an empty password, which
    # then arrives as `Basic grafana-agent:` and gets a 401.
    body = {
        "name": CP_NAME,
        "type": "webhook",
        "settings": {
            "httpMethod": "POST",
            "url": url,
            "username": "grafana-agent",
            "password": secret,
        },
        "disableResolveMessage": False,
    }
    existing = {cp["name"]: cp for cp in api("GET", "/api/v1/provisioning/contact-points")}
    if CP_NAME in existing:
        uid = existing[CP_NAME]["uid"]
        api("PUT", f"/api/v1/provisioning/contact-points/{uid}", body)
        print(f"updated contact point {CP_NAME} ({uid}) -> {url}")
    else:
        uid = api("POST", "/api/v1/provisioning/contact-points", body)["uid"]
        print(f"created contact point {CP_NAME} -> {url}")

    stored = next(
        cp
        for cp in api("GET", "/api/v1/provisioning/contact-points")
        if cp.get("uid") == uid
    )
    password = (stored.get("settings") or {}).get("password")
    if not password or password == "":
        raise SystemExit(
            f"ERROR: {CP_NAME} has an empty password — Grafana will send a blank "
            "credential and the app will answer 401."
        )
    print(f"verified: password is stored (reads back as {password!r})")
    return uid


def add_route() -> dict:
    policy = api("GET", "/api/v1/provisioning/policies")
    before = json.dumps(policy, indent=1)

    routes = [
        r
        for r in policy.get("routes", [])
        if r.get("receiver") != CP_NAME
    ]
    routes.append(
        {
            "receiver": CP_NAME,
            "object_matchers": [["grafana_folder", "=~", FOLDERS]],
            "group_by": ["grafana_folder", "alertname"],
            "continue": False,
        }
    )
    policy["routes"] = routes
    after = api("PUT", "/api/v1/provisioning/policies", policy)
    print("\npolicy before:\n" + before)
    print("\npolicy after:\n" + json.dumps(after or {}, indent=1))
    return after


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True, help="public /api/v1/webhooks/grafana URL")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.dry_run:
        current = api("GET", "/api/v1/provisioning/policies")
        print(json.dumps(current, indent=1))
        raise SystemExit(0)

    upsert_contact_point(args.url, os.environ["WEBHOOK_SECRET"])
    add_route()
    print("\ndone. test with: Alerting -> Contact points -> incident-agent -> Test")
