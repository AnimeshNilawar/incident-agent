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
| PostHog? | **PostHog Cloud, US region**, project `547934`. `d.micuppa.com` proxies the whole API (not just ingest) — verified: a HogQL query against it returns 200. Both `d.micuppa.com` and `us.posthog.com` work. |

## Grafana state as of 2026-11-16 (checked with the service-account token)

12 Micuppa rules, not 7:

- **7 in `Micuppa Production`** (`fr9x9m`): memory, CPU, 5xx, P95 latency, active DB connections, active queries, DB size. `labels: null` on all of them. `for` durations were changed since the first check (memory/CPU/DB now `3m` instead of `5m`).
- **4 SLO burn-rate rules** in `grafana-slo`: `Micuppa API Availability` and `Micuppa API Latency`, critical and warning. Labels carry `alert_type`, `severity`, `slo_name` — **no service label**.
- **1 test rule** `Test alert - contact point`, which sends `service_name: backend`. That is the only rule with a service-ish label, and it is not a Cloud Run service name — hence `aliases` in `services.yaml`.

Contact points: `email-contact` exists three times (email, oncall, **webhook**), plus `grafana-insight-processor` (webhook, Asserts). The webhook one points at `https://removal-pavilion-sulfur.ngrok-free.dev/api/v1/webhooks/grafana` — an ngrok tunnel, i.e. a local dev server. **That path is now served by this app** (`/api/v1/webhooks/grafana` is an alias of `/hook/grafana`), so an existing contact point keeps working.

⚠️ **Notification policy root receiver is `empty`, and there are no nested routes.** No contact point is named `empty`. Emails do arrive, so something is routing them, but it is not visible in the provisioned policy tree — check the Alerting UI before trusting any route you add.

## LLM reality check (measured, not assumed)

`gemini-3.8-flash` — the model you specified — **read-timed-out at 90s**. Seconds later `gemini-3.7-flash` and `gemini-flash-latest` both returned **503 "high demand"**. Only `gemini-3.6-flash` and the flash-lite models answered cleanly. Also: `gemini-2.5-flash` now returns 404 "no longer available to new users".

So `summarize.py` tries `LLM_MODEL` then `LLM_FALLBACK_MODELS` in order, and still posts a deterministic summary if every model fails. Gemini 3 models emit thinking tokens, so `max_tokens=2048` — 60 was enough to return a truncated `{`.
| Frontend alerts exist? | **No** PostHog alerts configured yet. The frontend path is untested until you create one. |

Repos: backend `Micuppa/Spring-backend` (deploys from `New-features`), frontend `Micuppa/main-next-website` (deploys from `main`). Neither is cloned into the agent image yet — the code-context tier is deliberately not built.

## Files

| File | Job |
|---|---|
| `main.py` | FastAPI receiver, secret check, cooldown, background pipeline |
| `alert.py` | Normalise both webhook payloads → `Incident`; alert-title → service routing |
| `sources.py` | Cloud Run logs, Cloud Run revisions (commit-sha), PostHog HogQL |
| `digest.py` | Collapse 500 log lines into ~12 signatures |
| `summarize.py` | LLM call with model fallback chain; deterministic fallback if all fail |
| `notify.py` | Discord embed (`DRY_RUN=1` prints it instead of posting) |
| `config.py` | Loads `.env` for local runs (Cloud Run env vars win) |
| `services.yaml` | Service registry, label aliases, alert-title map |
| `test_digest.py` | Checks clustering + routing + payload parsing |
| `simulate.py` | Full pipeline run with real creds, prints the Discord payload |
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

- **No `service` label on any of the 12 rules** — and no `resource.label.service_name` either. Routing is by alert title. Works today, breaks silently on rename. Fix: add `labels: {service: micuppa-backend-india}` to each rule; `alert_map` then becomes a fallback only.
- **PostHog alert payload shape is still a guess.** Verify with `DEBUG_RAW=1` and one real delivery.
- **No frontend alerts exist yet**, so nothing exercises the PostHog path. Frontend is Next.js on Cloud Run, so a Grafana 5xx alert works there too — worth adding alongside the PostHog one.
- **Cooldown is in-process** → Cloud Run must run `--max-instances=1`. Move to Firestore before scaling out.
- **Log filtering is substring-based.** Stack-trace follow-on lines survive when the keyword is only on the first line; 24 lines were suppressed but some frames still reached the model. Visible as "Filtered" in Discord.
- **Only the latest revision is inspected**, so a deploy that is *not* the trigger still gets reported as "Changed". `minutes_before` is what makes that readable.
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
