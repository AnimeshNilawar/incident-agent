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
| Grafana alert rules have a `service` label? | **No.** All 7 rules have `labels: null`. Matching is done by alert *title* via `alert_map` until labels are added. |
| Existing contact point? | Email only (`email-contact` → admin@micuppa.com). No Discord, no webhook. |
| PostHog? | **Self-hosted** at `https://d.micuppa.com`, not PostHog Cloud. Needs a personal API key — the `phc_...` token in the frontend env is the public client token and cannot query. |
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
| `notify.py` | Discord embed |
| `services.yaml` | Service registry — the file that makes routing work |
| `test_digest.py` | Checks clustering + routing + payload parsing |

## Run

```bash
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
python test_digest.py
uvicorn main:app --port 8080
```

Then wire it up:

1. **Grafana Cloud** → Alerting → Contact points → New → Webhook
   URL `https://<cloud-run-url>/hook/grafana`, Authorization header `X-Webhook-Secret: <secret>`.
   Attach it to the `Backend Alerts` notification policy.
2. **PostHog** → Alerts → your error-tracking alert → destination *Webhook*, same URL `/hook/posthog`.
3. Send one real delivery of each and paste it to me — the PostHog payload shape is guessed in `alert.py`, and Grafana's grouping/`groupKey` behaviour is worth confirming against a live retry.

## IAM (read-only, nothing else)

```
roles/logging.viewer
roles/run.viewer
```

## Known gaps

- **No `service` label on Grafana rules.** Routing by title works but breaks silently when a rule is renamed. Adding `service=micuppa-backend-india` to the rules makes `alert_map` redundant.
- **PostHog alert payload shape is a guess.** Verify with one real delivery.
- **No frontend alerts exist yet**, so nothing exercises the PostHog path.
- **Cooldown is in-process** → Cloud Run must run `--max-instances=1`. Move to Firestore before scaling out.
- **No code-context tier.** Deferred on purpose: deploy time + commit SHA covers most of the value at zero risk.

## Deploy (when the credentials exist)

```bash
gcloud run deploy incident-agent --source . --region asia-south1 --project micuppa \
  --no-allow-unauthenticated=false --max-instances=1 \
  --set-env-vars GCP_PROJECT=micuppa,GCP_REGION=asia-south1 \
  --set-secrets DISCORD_WEBHOOK_URL=discord-webhook:latest,WEBHOOK_SECRET=webhook-secret:latest,POSTHOG_API_KEY=posthog-key:latest
```

The endpoint must be publicly reachable for Grafana Cloud to POST to it; the shared secret is the gate.
