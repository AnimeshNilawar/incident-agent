# Micuppa incident agent

Read-only. Grafana or PostHog fires → this fetches the evidence → one LLM summary → one Discord message.

```
Grafana webhook ─┐
                 ├→ parse → resolve service → collect (logs, deploy, posthog) → Gemini → Discord
PostHog webhook ─┘
```

## What was verified against the real project (2026-11-16)

| Question | Answer |
|---|---|
| Frontend on Cloud Run? | **Yes** — `micuppa-frontend-india`, asia-south1. **Next.js** (SSR), so its Cloud Run logs are real server logs, not just access logs. |
| Image tags contain a git SHA? | **No** — digest only (`@sha256:...`). But revisions carry a **`commit-sha` label** from the Cloud Build deploy, so the exact commit is still available. |
| How many services? | 6 in project `micuppa` — see `services.yaml`. Only 1 has Grafana alerts today. |
| Grafana alert rules have a `service` label? | **No.** Confirmed from a real firing email: labels are only `alertname`, `grafana_folder`, `resource.label.project_id`, `resource.type`. There is no `resource.label.service_name` either, so the alert does not even name the service. Routing is by alert *title* via `alert_map`. |
| Existing contact point? | Email only (`email-contact` → admin@micuppa.com). No Discord, no webhook. |
| PostHog? | **PostHog Cloud.** `d.micuppa.com` is a reverse proxy for the *ingest* endpoint only, so server-side queries must go to `us.posthog.com` or `eu.posthog.com`. Needs a personal API key (`phx_...`) — the `phc_...` token in the frontend env is the public client token and cannot query. |
| Frontend alerts exist? | **No** PostHog alerts configured yet. The frontend path is untested until you create one. |

Repos: backend `Micuppa/Spring-backend` (deploys from `New-features`), frontend `Micuppa/main-next-website` (deploys from `main`). Neither is cloned into the agent image yet — the code-context tier is deliberately not built.

## Files

| File | Job |
|---|---|
| `main.py` | FastAPI receiver, secret check, cooldown, background pipeline |
| `alert.py` | Normalise both webhook payloads → `Incident`; alert-title → service routing |
| `sources.py` | Cloud Run logs, Cloud Run revisions (commit-sha), PostHog HogQL |
| `digest.py` | Collapse 500 log lines into ~12 signatures |
| `summarize.py` | One Gemini call with a JSON schema; deterministic fallback if it fails |
| `notify.py` | Discord embed (`DRY_RUN=1` prints it instead of posting) |
| `services.yaml` | Service registry — the file that makes routing work |
| `test_digest.py` | Checks clustering + routing + payload parsing |
| `simulate.py` | Full pipeline preview with zero credentials |
| `Dockerfile` | Cloud Run image |

## Run

```bash
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
python test_digest.py
python simulate.py          # preview the Discord message, no credentials needed
uvicorn main:app --port 8080
```

Then wire it up:

1. **Grafana Cloud** → Alerting → Contact points → New → Webhook
   URL `https://<cloud-run-url>/hook/grafana`, custom header `X-Webhook-Secret: <secret>`.
   Attach it to the `Backend Alerts` notification policy. Keep the email contact point too.
2. **PostHog Cloud** → Alerts → destination *Webhook*, URL `/hook/posthog`. Also add a Discord destination directly if you want the raw alert immediately.
3. Run once with `DEBUG_RAW=1` and send a real delivery of each. The raw body is printed; paste it back and the parser gets tightened. The PostHog payload shape is the only guessed piece.

## IAM (read-only, nothing else)

```
roles/logging.viewer
roles/run.viewer
```

## Known gaps

- **No `service` label on Grafana rules** — and no `resource.label.service_name` either. Routing by title works but breaks silently when a rule is renamed. Fix: add `labels: {service: micuppa-backend-india}` to each of the 7 rules, then `alert_map` becomes a fallback only.
- **PostHog alert payload shape is a guess.** Verify with `DEBUG_RAW=1` and one real delivery.
- **No frontend alerts exist yet**, so nothing exercises the PostHog path. Frontend is Next.js on Cloud Run, so a Grafana 5xx alert works there too — worth adding alongside the PostHog one.
- **Cooldown is in-process** → Cloud Run must run `--max-instances=1`. Move to Firestore before scaling out.
- **No code-context tier.** Deferred on purpose: deploy time + commit SHA covers most of the value at zero risk.

## Deploy

```bash
gcloud run deploy incident-agent --source . --region asia-south1 --project micuppa \
  --max-instances=1 --allow-unauthenticated \
  --set-env-vars GCP_PROJECT=micuppa,GCP_REGION=asia-south1,POSTHOG_API_HOST=https://us.posthog.com,POSTHOG_PROJECT_ID=<id> \
  --set-secrets DISCORD_WEBHOOK_URL=discord-webhook:latest,WEBHOOK_SECRET=webhook-secret:latest,POSTHOG_API_KEY=posthog-key:latest
```

The service account needs `roles/logging.viewer` and `roles/run.viewer` (read-only, nothing else).
The endpoint must be publicly reachable for Grafana Cloud to POST to it; the shared secret is the gate.
