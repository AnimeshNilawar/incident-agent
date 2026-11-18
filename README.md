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

`gemini-3.8-flash` **failed on nearly every call** on 2026-11-16 — read-timeouts at 90s, and `gemini-3.7-flash` / `gemini-flash-latest` returned **503 "high demand"** within the same minute. `gemini-2.5-flash` now returns 404 "no longer available to new users". Only `gemini-3.6-flash` and the flash-lite models answered reliably.

So **`gemini-3.6-flash` is the primary**, with `gemini-flash-lite-latest` as the only fallback. If every model fails, a deterministic summary is still posted — never silence. Gemini 3 emits thinking tokens, so `max_tokens=2048`; 60 was enough to return a truncated `{`.

## PostHog wiring

PostHog error tracking emits three **internal events**, not insights alerts — there are **0 Alerts** configured on this project:

| Internal event | Their existing destination |
|---|---|
| `$error_tracking_issue_created` | "Post to Discord on issue created" |
| `$error_tracking_issue_spiking` | "Post to Discord on issue spiking" ← the real alert |
| `$error_tracking_issue_reopened` | "Post to Discord on issue reopened" |

All three are `internal_destination` (Discord-formatted). **Applied 2026-11-16:** all three now post to the agent's Discord channel (`1571775906601762876`), so error alerts and incident summaries share one timeline. Previously they went to a separate channel (`1542056811404853349`).

A fourth destination feeds the agent:

| | |
|---|---|
| Name | `Incident agent - error spike` |
| ID | `01a1e369-ba81-0000-4915-84f4296942d2` |
| Template | `template-webhook` (HTTP Webhook) — `native-webhook` is UI-only and rejects API creation |
| Fires on | **regular `$exception` events** (source `events`) |
| URL | `https://<ngrok-domain>/hook/posthog?secret=<WEBHOOK_SECRET>` |

**Why `$exception` and not `$error_tracking_issue_created`:** a custom webhook destination cannot consume `internal-events`. That was verified the hard way — the destination was configured for `$error_tracking_issue_created`/`_spiking` with correct filters *and* correct compiled bytecode, the raw `internal_destination` fired twice for the same event, and the custom destination logged **0 invocations**. `internal-events` is reserved for PostHog's own notification functions. So the agent subscribes to the underlying `$exception` event and dedupes itself.

Body (a contract, not a guess — `parse_posthog()` reads exactly these keys):

```json
{
  "title": "PostHog frontend error",
  "service": "web-app",
  "status": "firing",
  "started_at": "{event.timestamp}",
  "fingerprint": "{event.properties.$exception_fingerprint}",
  "value": "{event.properties.$exception_level}",
  "url": "{project.url}/error_tracking"
}
```

`started_at` is not optional: without it the summary shows `Started: unknown` and the deploy correlation degrades to "unknown time before the alert". `{event.timestamp}` resolves to ISO UTC and the agent converts it to IST.

The body is deliberately static-plus-numbers: exception names and descriptions routinely contain quotes and newlines, which would produce invalid JSON inside a PostHog template. The agent fetches the actual exception types/messages/pages itself via HogQL, so nothing is lost.

Because this fires per `$exception` **event**, not per issue, `fingerprint` does the dedupe: the agent suppresses repeats of the same `$exception_fingerprint` for `COOLDOWN_SECONDS` (1800). Cost of a suppressed repeat is one HTTP round trip — the collectors and LLM never run.

> PostHog's invoke API renders the template but **mocks `fetch`**, so it proves the payload and sends nothing. A real delivery needs a live spiking event.

**Empty is ambiguous, so the agent checks.** Zero exceptions in 30 minutes normally means the frontend is healthy — but it also means nothing arrived. To tell them apart the agent probes `POSTHOG_INGESTION_PROBE_MINUTES` (default 360) of *any* events: if even that is empty, it reports `posthog: 0 events in the last 6h (ingestion looks down)` as a gap instead of implying a clean frontend. The probe window is deliberately much wider than the incident window because this site is low-traffic.

> ⚠️ None of this fires until frontend ingestion is restored (see below).

## Grafana routing (already applied)

`setup_routing.py` created the `incident-agent` webhook contact point and added one child route to the notification policy:

```
root  receiver=empty                                  (untouched, on purpose)
 └── route: grafana_folder =~ "Micuppa Production|Grafana SLO|Prod-eng"
           receiver=incident-agent, group_by=[grafana_folder, alertname]
```

That is all 12 Micuppa rules. The root receiver is deliberately **not** changed — pointing it at `incident-agent` would send the hundreds of Grafana Cloud / Asserts / Kubernetes rules to Discord too.

Re-run it whenever the ngrok domain changes:

```bash
python setup_routing.py --url https://<domain>/api/v1/webhooks/grafana
```
| Frontend alerts exist? | **No** PostHog alerts configured yet. The frontend path is untested until you create one. |

Repos: backend `Micuppa/Spring-backend` (deploys from `New-features`), frontend `Micuppa/main-next-website` (deploys from `main`). Neither is cloned into the agent image yet — the code-context tier is deliberately not built.

## Files

| File | Job |
|---|---|
| `main.py` | FastAPI receiver, secret check, cooldown, dispatch (inline or Cloud Tasks) |
| `tasks.py` | Cloud Tasks enqueue, OIDC verification for `/task/run`, queue depth |
| `alert.py` | Normalise both webhook payloads → `Incident`; alert-title → service routing |
| `sources.py` | Cloud Run logs, Cloud Run revisions (commit-sha), PostHog HogQL |
| `digest.py` | Collapse 500 log lines into ~12 signatures |
| `summarize.py` | LLM call with model fallback chain; deterministic fallback if all fail |
| `notify.py` | Discord embed (`DRY_RUN=1` prints it instead of posting) |
| `config.py` | Loads `.env` for local runs (Cloud Run env vars win) |
| `tz.py` | Renders times in `DISPLAY_TZ` (default `Asia/Kolkata` / IST) |
| `setup_routing.py` | Creates the contact point + notification-policy route (idempotent) |
| `services.yaml` | Service registry, label aliases, alert-title map |
| `test_digest.py` | Checks clustering + routing + payload parsing |
| `simulate.py` | Full pipeline run with real creds, prints the Discord payload |
| `Dockerfile` | Cloud Run image |

## Run

```bash
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
python test_digest.py
python simulate.py          # preview the Discord message, no posting
uvicorn main:app --host 0.0.0.0 --port 8080
```

Locally `DISPATCH=inline`, so the pipeline runs in a background task and no queue is needed. On Cloud Run it must be `DISPATCH=cloudtasks` — see Deploy.

**The agent listens on port 8080.** In a second terminal:

```bash
ngrok http 8080
```

Then point Grafana at `https://<ngrok-domain>/api/v1/webhooks/grafana` (the `incident-agent` contact point already uses `removal-pavilion-sulfur.ngrok-free.dev`). If ngrok gives you a different domain, re-run:

```bash
python setup_routing.py --url https://<new-domain>/api/v1/webhooks/grafana
```

Test it from Grafana: **Alerting → Contact points → `incident-agent` → Test**. That exercises Grafana → ngrok → this app → Discord for real.

> `--host 0.0.0.0` matters on Windows: bound to `127.0.0.1` only, ngrok may still reach it, but other devices cannot.

Then wire it up:

1. **Grafana Cloud** → Alerting → Contact points → New → Webhook
   URL `https://<cloud-run-url>/hook/grafana`, custom header `X-Webhook-Secret: <secret>`.
   Attach it to the `Backend Alerts` notification policy. Keep the email contact point too.
2. **PostHog Cloud** → Alerts → destination *Webhook*, URL `/hook/posthog`. Also add a Discord destination directly if you want the raw alert immediately.
3. Run once with `DEBUG_RAW=1` and send a real delivery of each. Grafana's payload is verified; the PostHog body is now a documented contract (see PostHog wiring).

## IAM (read-only, nothing else)

```
roles/logging.viewer
roles/run.viewer
```

## Notification fan-out (email + Discord)

Grafana has three ways to route, and only one of them fans out:

- **Rule-level `notification_settings.receiver`** — one receiver, always wins, bypasses the policy tree. This is what was silently defeating everything.
- **Duplicate contact-point names** — look like they fan out, but don't. Verified: `email-contact` existed three times (email, oncall, webhook); a firing rule with that receiver reached email and never reached the webhook.
- **Notification policy with sibling routes** — the only real fan-out.

The working setup — three sibling routes, each must `continue` except the last:

```
root receiver: email-contact          (unmatched alerts email; must be a REAL contact point)
route 1: service =~ "micuppa-backend-india" -> incident-agent   continue: true   (Discord, enriched)
route 2: service =~ "micuppa-backend-india" -> email-contact    continue: true   (email)
route 3: service =~ "micuppa-backend-india" -> oncall-alerts    continue: false  (Grafana OnCall -> phone push)
```

`continue: true` on every route but the last is what makes all three fire. The 7 backend rules carry `service: micuppa-backend-india` and have **no** rule-level receiver, so the policy governs them.

Contact-point names must be unique for any of this to be predictable. `oncall-alerts` is the Grafana OnCall integration (mobile push) — it used to share the name `email-contact`, which is why the phone stopped buzzing when the names were deduplicated and only one route existed.

**The 4 SLO burn-rate rules are still email-only.** The SLO app owns them, their rule-level receiver is `email-contact`, and the provisioning API rejects writes (`interval (0s)`). Change that in the SLO app UI, but note it accepts one contact point — so it's email *or* Discord for those four, not both.

Also: the contact point names had to become unique for any of this to be predictable — `oncall-alerts` and the duplicate webhook point were renamed/removed.

## Severity routing (live)

Rules carry `severity: critical|warning`; the policy decides channels.

```
root: email-contact
critical -> incident-agent (continue) -> email-contact (continue) -> oncall-alerts (phone)
warning  -> incident-agent, mute_time_intervals: ["night"]
mute "night" = 01:00-08:00 Asia/Kolkata, every day
```

| Severity | Discord | Email | Phone |
|---|---|---|---|
| critical | ✅ | ✅ | ✅ |
| warning | ✅ | ❌ | ❌ (muted 01:00-08:00) |

Critical: Backend 5xx · Frontend 5xx · (SLO burn-rate critical, email-only — app-managed)
Warning: P95 latency · CPU · memory · DB connections · DB queries · DB size

Tested with one synthetic rule per severity: both reached Discord, critical additionally emailed and pushed. **A 5xx rule cannot be force-fired** — Cloud Monitoring emits no series when the count is zero, so the threshold never evaluates. That is correct behaviour, not a fault.

### Frontend JS error volume

Grafana can't query PostHog directly here — that needs an Infinity datasource, and the API token lacks `datasources:create` (the existing `grafanacloud-infinity` has no auth and silently falls back to its sample data). So the agent publishes the count instead:

```
agent (on every frontend incident) -> custom.googleapis.com/micuppa/frontend_exceptions_30m
Grafana rule "Frontend JS Error Volume" -> stackdriver query > 50 -> severity critical
```

`publish_frontend_metric()` in `sources.py` writes a Cloud Monitoring gauge with the 30-minute `$exception` count. Needs `roles/monitoring.metricWriter` on the runtime SA. The threshold (50) is a guess — tune it once you know a normal 30-minute error count.

Known limit: the gauge is only written when a frontend incident task runs, i.e. when an exception arrives. If exceptions stop arriving because something upstream broke, the metric goes stale rather than reporting zero.

## Gotchas that cost real time

**Rule-level `notification_settings.receiver` overrides the notification policy entirely.** All 12 Micuppa rules had `receiver: "email-contact"` set on the rule itself, so the policy route to `incident-agent` was never used — alerts only emailed. If alerts stop reaching Discord, check the rules, not the policy:

```bash
curl -s -H "Authorization: Bearer $GRAFANA_TOKEN" \
  "$GRAFANA_URL/api/v1/provisioning/alert-rules" \
  | jq -r '.[] | "\(.title)\t\(.notification_settings.receiver)"'
```

The 4 SLO burn-rate rules are generated by the SLO app and **reject** provisioning writes (`invalid alert rule: interval (0s) should be non-zero`). Change their contact point in the SLO app UI, not the API.

**`isPaused` is read-only through the provisioning API in Grafana 13.4.** A `PUT` with `isPaused: true` returns 200 and is silently ignored. To disable a rule, change its expression so it cannot fire.

**Never call the pipeline directly from an `async def`.** It blocks the event loop for the whole 40-60s, so every webhook arriving behind it waits — measured at **56s** webhook latency, after which Cloud Run aborted them with "request was aborted after waiting too long for an available instance". `/task/run` uses `run_in_threadpool`; after the fix, 4 concurrent webhooks returned in 0.38-0.44s and all 4 delivered.

**`/healthz` is intercepted by Google's front end on `*.run.app`.** Use `/health`.

## Known gaps

- **Notification-policy root receiver is `empty`.** Deliberately left alone: Micuppa rules route through the child route, everything else still goes nowhere. If you want the Grafana Cloud / Asserts / Kubernetes rules delivered somewhere, that is a separate decision.
- **The `Grafana SLO` folder match is title-based**, so any future non-Micuppa SLO alerts in that folder will also reach Discord.
- **No `service` label on any of the 12 rules** — and no `resource.label.service_name` either. Routing is by alert title. Works today, breaks silently on rename. Fix: add `labels: {service: micuppa-backend-india}` to each rule; `alert_map` then becomes a fallback only.
- **PostHog ingestion is dead.** No events since 2026-10-19; the deployed frontend bundles `posthog` but not the `phc_` token or host, so `NEXT_PUBLIC_*` was missing at build time. The PostHog path cannot fire until the frontend is rebuilt with those vars.
- **No frontend alerts exist yet**, so nothing exercises the PostHog path. Frontend is Next.js on Cloud Run, so a Grafana 5xx alert works there too — worth adding alongside the PostHog one.
- **Cooldown is in-process** → Cloud Run must run `--max-instances=1`. Move to Firestore before scaling out.
- **Log filtering is substring-based.** Stack-trace follow-on lines survive when the keyword is only on the first line; 24 lines were suppressed but some frames still reached the model. Visible as "Filtered" in Discord.
- **Only the latest revision is inspected**, so a deploy that is *not* the trigger still gets reported as "Changed". `minutes_before` is what makes that readable.
- **No code-context tier.** Deferred on purpose: deploy time + commit SHA covers most of the value at zero risk.

## Deploy — free tier, via Cloud Tasks

Cloud Run's free tier requires default CPU throttling, which kills work started after the response. So the webhooks only enqueue and Cloud Tasks calls `POST /task/run`, where CPU is guaranteed. `--min-instances=0`, no `--no-cpu-throttling`, and Cloud Tasks' 1M free operations/month means this runs at **$0** at Micuppa's volume.

```bash
export PROJECT=micuppa REGION=asia-south1 SERVICE=incident-agent

gcloud services enable run.googleapis.com cloudtasks.googleapis.com \
  secretmanager.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com --project=$PROJECT

# Two service accounts: one runs the service, one is the queue's caller.
gcloud iam service-accounts create incident-agent --project=$PROJECT
gcloud iam service-accounts create incident-agent-invoker --project=$PROJECT
RUNTIME=incident-agent@$PROJECT.iam.gserviceaccount.com
INVOKER=incident-agent-invoker@$PROJECT.iam.gserviceaccount.com

# Read-only, exactly what the collectors need.
for ROLE in roles/logging.viewer roles/run.viewer; do
  gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:$RUNTIME --role=$ROLE
done
```

`secretmanager.secretAccessor` is granted **per secret**, never project-wide — otherwise this service could read `BREVO_API_KEY`, the PhonePe secrets and `firebase-admin-sdk-secrete`, which it has no business seeing. Do this after creating the secrets below:

```bash
for S in discord-webhook webhook-secret llm-key posthog-key; do
  gcloud secrets add-iam-policy-binding $S --project=$PROJECT \
    --member=serviceAccount:$RUNTIME --role=roles/secretmanager.secretAccessor
done
```

Create the secrets (values never go into the deploy command):

```bash
printf '%s' "$DISCORD_WEBHOOK_URL" | gcloud secrets create discord-webhook --data-file=-
printf '%s' "$WEBHOOK_SECRET"     | gcloud secrets create webhook-secret  --data-file=-
printf '%s' "$LLM_API_KEY"        | gcloud secrets create llm-key         --data-file=-
printf '%s' "$POSTHOG_API_KEY"    | gcloud secrets create posthog-key     --data-file=-
```

Deploy in **inline** mode first — `SERVICE_URL` is not known until the service exists:

```bash
gcloud run deploy $SERVICE --source . --region=$REGION --project=$PROJECT \
  --min-instances=0 --max-instances=1 --concurrency=10 --cpu=2 --memory=1Gi --cpu-boost \
  --timeout=300 \
  --service-account=$RUNTIME --allow-unauthenticated \
  --set-env-vars=GCP_PROJECT=$PROJECT,GCP_REGION=$REGION,DISPATCH=inline,\
LLM_MODEL=gemini-3.6-flash,LLM_FALLBACK_MODELS=gemini-flash-lite-latest,LLM_TIMEOUT=45,\
POSTHOG_HOST=https://d.micuppa.com,POSTHOG_PROJECT_ID=547934,DISPLAY_TZ=Asia/Kolkata \
  --set-secrets=DISCORD_WEBHOOK_URL=discord-webhook:latest,WEBHOOK_SECRET=webhook-secret:latest,\
LLM_API_KEY=llm-key:latest,POSTHOG_API_KEY=posthog-key:latest

URL=$(gcloud run services describe $SERVICE --region=$REGION --format='value(status.url)')
gcloud tasks queues create incident-agent --location=$REGION --project=$PROJECT

# The runtime SA enqueues, reads depth, and must be allowed to ACT AS the invoker
# SA so Cloud Tasks can mint the OIDC token. Without the actAs binding the
# webhook fails with 500 "lacks iam.serviceAccounts.actAs".
gcloud tasks queues add-iam-policy-binding incident-agent --location=$REGION --project=$PROJECT \
  --member=serviceAccount:$RUNTIME --role=roles/cloudtasks.enqueuer
gcloud tasks queues add-iam-policy-binding incident-agent --location=$REGION --project=$PROJECT \
  --member=serviceAccount:$RUNTIME --role=roles/cloudtasks.viewer
gcloud iam service-accounts add-iam-policy-binding $INVOKER --project=$PROJECT \
  --member=serviceAccount:$RUNTIME --role=roles/iam.serviceAccountUser
gcloud run services add-iam-policy-binding $SERVICE --region=$REGION \
  --member=serviceAccount:$INVOKER --role=roles/run.invoker
```

Then switch the dispatcher on:

```bash
gcloud run services update $SERVICE --region=$REGION \
  --update-env-vars=DISPATCH=cloudtasks,SERVICE_URL=$URL,TASKS_QUEUE=incident-agent,TASKS_SA_EMAIL=$INVOKER
```

Point both senders at the new URL:

```bash
python setup_routing.py --url $URL/api/v1/webhooks/grafana
# and in PostHog: the destination URL becomes $URL/hook/posthog?secret=...
```

Verify with `curl $URL/health` — it should show `"dispatch":"cloudtasks"` and a `queue_depth`. A stuck backlog is only visible there and in the Cloud Tasks console, nowhere in Grafana.

> **Use `/health`, not `/healthz`.** Google's front end intercepts `/healthz` on `*.run.app` and returns its own 404 — the request never reaches the container. `/healthz` still exists as a local alias, and the app registers both.

`--max-instances=1` is still required: the dedupe cooldown is in-process. `--timeout=300` gives one incident room to finish.
