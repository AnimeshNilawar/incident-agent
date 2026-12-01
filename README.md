<div align="center">

# 🚨 Incident Agent

**Alert webhook → evidence collection → LLM summary → one Discord message**

[![Python](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.163-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![Google Cloud](https://img.shields.io/badge/Google%20Cloud-Cloud%20Run-4285F4?logo=googlecloud&logoColor=white)](https://cloud.google.com/run)
[![Discord](https://img.shields.io/badge/output-Discord-5865F2?logo=discord&logoColor=white)](https://discord.com)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen)]()

</div>

An on-call agent that turns a raw monitoring alert into one Discord message an engineer can act on in 30 seconds.

When Grafana or PostHog fires, the agent collects the same evidence a responder would grab by hand — the error logs, the deploy that just shipped, the frontend exceptions — sends it through a single LLM call with strict guardrails, and posts one structured summary.

Read-only by design: it never restarts, scales, or rolls back anything.

```mermaid
flowchart LR
    A[Grafana alert] -->|webhook + secret| B[FastAPI receiver]
    C[PostHog exception] -->|webhook + secret| B
    B -->|enqueue| D[Cloud Tasks]
    D -->|OIDC token| E[POST /task/run]
    E --> F{Collectors<br/>each fails soft}
    F --> G[Cloud Run logs<br/>15 min, ERROR only]
    F --> H[Latest revision<br/>+ commit SHA]
    F --> I[PostHog HogQL<br/>exceptions, 30 min]
    G --> J[Cluster 500 lines<br/>into 12 signatures]
    H --> K[LLM summary<br/>model fallback chain]
    I --> K
    J --> K
    K --> L[One Discord embed]
```

## The problem

A pager tells you *that* something broke, not *what*. The first ten minutes of an incident are usually the same manual work:

- open Grafana, read the rule, guess which service it maps to
- copy the alert window into a log query and scroll
- check whether a deploy landed just before the first error
- check the frontend error tracker on a different product
- then write it up for whoever else joins

Most of that is mechanical. It is also where a tired engineer misses the deploy that explains everything.

## What it does

| Step | Behaviour |
|---|---|
| **Ingest** | One `POST` endpoint per source. Shared-secret auth via header, `?secret=`, Bearer, or Basic (Grafana contact points send Basic). |
| **Normalise** | Grafana and PostHog payloads become one `Incident` model: source, title, service, status, start time, links, annotations. |
| **Route** | Service resolved from an alert label → an alias → a title map, because real alert rules often carry no service label at all. |
| **Collect** | Cloud Run `severity>=ERROR` logs for the incident window, the newest Cloud Run revision with its `commit-sha` label, and PostHog `$exception` aggregates via HogQL. |
| **Compress** | 500 raw log lines collapse into ≤12 clusters by replacing UUIDs, IPs, timestamps and numbers with placeholders, keeping one original line per cluster. |
| **Summarise** | One JSON-constrained LLM call: headline, impact, observed facts, hypothesis, confidence, next steps. Falls back through a model chain, then to a deterministic summary. |
| **Notify** | One Discord embed with clickable links, the deploy delta in minutes, and any evidence gaps stated explicitly. |
| **Dedupe** | Repeats of the same fingerprint are suppressed for `COOLDOWN_SECONDS` (default 30 min) before any collector runs. |

## Sample output

```
🔴 backend-api — checkout 5xx spike right after deploy
Started    2026-11-16 01:00 IST
Changed    rev/backend-api-00042-x7k at 00:56 IST (4 min before the alert) · a3f9c21
Impact     Checkout requests are failing; 5xx ratio above 1% for 6 minutes.
Observed   • log x312: deadline exceeded calling payments-db:5432 after 30000ms
           • log x48:  POST /v1/checkout returned 500
           • deploy rev-00042 4 min before the first error, commit a3f9c21
Hypothesis A connection-pool exhaustion path in the new checkout code is timing out on the
           payments database. (confidence: ⚠️ medium)
Next steps 1. Compare rev-00042 against the previous revision's pool config
           2. Check payments-db connection count and wait events
           3. Roll back rev-00042 if the pool is saturated
Gaps       none
```

The `Observed` lines are facts pulled from evidence, each traceable to a source. The `Hypothesis` is labelled as inference and carries a confidence value.

## How a request flows

1. Grafana or PostHog delivers a webhook. The secret is compared with `hmac.compare_digest`; a rejection logs the auth scheme, never the credential.
2. The sender gets `200` as soon as the incident is accepted — it never waits for the pipeline.
3. Depending on `DISPATCH`, the work either runs as a FastAPI background task (local) or is enqueued to Google Cloud Tasks (deployed).
4. Cloud Tasks calls `POST /task/run` with an OIDC token; the endpoint verifies the token's audience and caller identity before doing anything.
5. Collectors run. Every one of them is wrapped individually, so a broken API key or missing IAM role becomes a line in `Gaps` instead of a silent failure or a lost incident.
6. The LLM is called with a system prompt that forbids invented facts and caps confidence when the only signal is a deploy timestamp.
7. The embed is posted with `?wait=true`, so a malformed payload or a dead webhook raises immediately instead of disappearing.

## Engineering notes

These are the decisions that took the most thought, and why they exist:

| Decision | Why |
|---|---|
| **Threadpool, not inline `async`** | Running the 40–60 s pipeline inside the event loop blocked every webhook behind it. Measured: **56 s** webhook latency, then Cloud Run aborted requests waiting for an instance. Moving it to `run_in_threadpool` brought 4 concurrent webhooks back in **0.4 s**. |
| **Cloud Tasks instead of `BackgroundTasks` in prod** | Cloud Run's free tier throttles CPU after the response, killing background work. The webhook only enqueues; Cloud Tasks invokes a second request where CPU is guaranteed. Stays inside the free tier. |
| **Deterministic fallback summary** | If every model times out or rate-limits, the agent still posts the collected evidence with a clear "analysis unavailable" marker. Never silence, never a fake confident answer. |
| **Calibrated confidence in the prompt** | `high` requires a log line or metric tying the failure to a change. A deploy timestamp alone caps confidence at `medium`. Telemetry noise caps it at `low` and says so. |
| **Stale deploys are not suspects** | A revision from 12 hours ago is shown as "Last deploy — not recent, unlikely to be the cause" rather than presented as the change that broke things. |
| **Noise suppression is counted, not hidden** | OpenTelemetry exporter retries were the only `ERROR` lines for a real 5xx alert. They are filtered out and the suppressed count is published, so the reader can tell filtering happened. |
| **Empty ≠ healthy** | Zero frontend exceptions can mean "no errors" or "ingestion is dead". The agent probes a much wider window for *any* events and reports ingestion as a gap if it finds nothing. |
| **Secrets scoped per secret** | The runtime service account gets `secretAccessor` on exactly four secrets, never project-wide. Log/data roles are read-only (`logging.viewer`, `run.viewer`). |
| **OIDC on the internal endpoint** | `/task/run` is not protected by the webhook secret; it verifies a Google-signed identity token and the expected service-account email. |

## Tech stack

- **Python 3.12**, FastAPI, Pydantic v2
- **Google Cloud**: Cloud Run, Cloud Tasks, Cloud Logging, Cloud Monitoring, Secret Manager, Cloud Build
- **Gemini** via its OpenAI-compatible endpoint (plain `requests`, no vendor SDK)
- **PostHog** HogQL query API for frontend exceptions
- **Grafana Cloud** alerting, contact points and notification policies
- **Docker**, deployed as a single container

## Project layout

| File | Responsibility |
|---|---|
| `main.py` | FastAPI receiver, auth, cooldown, dispatch, health |
| `alert.py` | Payload normalisation and service routing |
| `sources.py` | The three collectors + Cloud Monitoring metric writer |
| `digest.py` | Log clustering into signatures |
| `summarize.py` | Prompt, model fallback chain, deterministic fallback |
| `notify.py` | Discord embed construction |
| `tasks.py` | Cloud Tasks enqueue, OIDC verification, queue depth |
| `models.py` | Shared Pydantic models (incident, evidence, summary) |
| `services.yaml` | Service registry: alert title → Cloud Run service, region, repo |
| `config.py` | `.env` loading for local runs |
| `tz.py` | Display timezone rendering (default IST) |
| `setup_routing.py` | Idempotent Grafana contact point + policy route setup |
| `test_digest.py` | Dependency-free self-checks (run with plain `python`) |
| `simulate.py` | Full pipeline preview with no credentials and no posting |
| `Dockerfile` | Container image |

## Quickstart

Requires Python 3.12+.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env      # fill in the values you have
python test_digest.py     # self-checks, no credentials needed
python simulate.py        # prints the Discord payload, posts nothing
uvicorn main:app --host 0.0.0.0 --port 8080
```

`simulate.py` runs the real pipeline with `DRY_RUN=1`. Without GCP/PostHog credentials the collectors fail on purpose and the message shows them as gaps — that is the fallback path working.

To receive real alerts locally, expose port 8080 (`ngrok http 8080`) and point a Grafana webhook contact point at `https://<domain>/api/v1/webhooks/grafana` with the secret in a custom header or Basic auth.

## Configuration

All configuration is environment variables; `.env` is only read for local runs.

| Variable | Default | Purpose |
|---|---|---|
| `WEBHOOK_SECRET` | — (required) | Shared secret for inbound webhooks |
| `DISCORD_WEBHOOK_URL` | — (required unless `DRY_RUN=1`) | Destination channel |
| `GCP_PROJECT` / `GCP_REGION` | — / `asia-south1` | Where logs and revisions are read |
| `SERVICES_FILE` | `services.yaml` | Service registry |
| `LLM_BASE_URL` | Gemini OpenAI-compatible | Chat-completions endpoint |
| `LLM_MODEL` | `gemini-3.8-flash` | Primary model |
| `LLM_FALLBACK_MODELS` | `gemini-3.6-flash,gemini-flash-lite-latest` | Comma-separated fallback chain |
| `LLM_TIMEOUT` | `90` | Per attempt, so a slow model is skipped rather than waited on |
| `LLM_API_KEY` | — | Model provider key |
| `POSTHOG_HOST` / `POSTHOG_PROJECT_ID` | `https://us.posthog.com` / — | Query API |
| `POSTHOG_API_KEY` | — | Personal API key (`phx_…`), not the public project token |
| `POSTHOG_INGESTION_PROBE_MINUTES` | `360` | Window used to tell "quiet" from "ingestion down" |
| `COOLDOWN_SECONDS` | `1800` | Dedupe window per fingerprint |
| `LOG_NOISE_PATTERNS` | OpenTelemetry patterns | `\|`-separated substrings dropped before clustering |
| `DISPLAY_TZ` | `Asia/Kolkata` | Rendered in the embed and the prompt |
| `DRY_RUN` | `0` | Print the payload instead of posting |
| `DEBUG_RAW` | `0` | Print raw webhook bodies while wiring a new sender |
| `DISPATCH` | `inline` | `inline` (local) or `cloudtasks` (deployed) |
| `TASKS_QUEUE`, `SERVICE_URL`, `TASKS_SA_EMAIL` | — | Required when `DISPATCH=cloudtasks` |

## Deploy (GCP, free tier)

The design fits Cloud Run's free tier: `min-instances=0`, default CPU throttling, and Cloud Tasks (1M free operations/month) carrying the long-running work.

```bash
export PROJECT=<your-project> REGION=asia-south1 SERVICE=incident-agent

gcloud services enable run.googleapis.com cloudtasks.googleapis.com \
  secretmanager.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com --project=$PROJECT

gcloud iam service-accounts create incident-agent --project=$PROJECT
gcloud iam service-accounts create incident-agent-invoker --project=$PROJECT
RUNTIME=incident-agent@$PROJECT.iam.gserviceaccount.com
INVOKER=incident-agent-invoker@$PROJECT.iam.gserviceaccount.com

# Read-only, exactly what the collectors need.
for ROLE in roles/logging.viewer roles/run.viewer; do
  gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:$RUNTIME --role=$ROLE
done

# Values are piped, so they never appear in a deploy command or shell history.
printf '%s' "$DISCORD_WEBHOOK_URL" | gcloud secrets create discord-webhook --data-file=-
printf '%s' "$WEBHOOK_SECRET"     | gcloud secrets create webhook-secret  --data-file=-
printf '%s' "$LLM_API_KEY"        | gcloud secrets create llm-key         --data-file=-
printf '%s' "$POSTHOG_API_KEY"    | gcloud secrets create posthog-key     --data-file=-

# Per-secret access, never project-wide.
for S in discord-webhook webhook-secret llm-key posthog-key; do
  gcloud secrets add-iam-policy-binding $S --project=$PROJECT \
    --member=serviceAccount:$RUNTIME --role=roles/secretmanager.secretAccessor
done
```

Deploy once in `DISPATCH=inline` (the service URL does not exist yet), then create the queue and switch to Cloud Tasks:

```bash
gcloud run deploy $SERVICE --source . --region=$REGION --project=$PROJECT \
  --min-instances=0 --max-instances=1 --concurrency=10 --cpu=2 --memory=1Gi \
  --timeout=300 --service-account=$RUNTIME --allow-unauthenticated \
  --set-env-vars=GCP_PROJECT=$PROJECT,GCP_REGION=$REGION,DISPATCH=inline,\
LLM_MODEL=gemini-3.6-flash,LLM_FALLBACK_MODELS=gemini-flash-lite-latest,\
POSTHOG_HOST=https://us.posthog.com,POSTHOG_PROJECT_ID=<id>,DISPLAY_TZ=Asia/Kolkata \
  --set-secrets=DISCORD_WEBHOOK_URL=discord-webhook:latest,WEBHOOK_SECRET=webhook-secret:latest,\
LLM_API_KEY=llm-key:latest,POSTHOG_API_KEY=posthog-key:latest

URL=$(gcloud run services describe $SERVICE --region=$REGION --format='value(status.url)')
gcloud tasks queues create incident-agent --location=$REGION --project=$PROJECT

# The runtime SA enqueues and must be able to act as the invoker SA,
# otherwise the webhook fails with "lacks iam.serviceAccounts.actAs".
gcloud tasks queues add-iam-policy-binding incident-agent --location=$REGION --project=$PROJECT \
  --member=serviceAccount:$RUNTIME --role=roles/cloudtasks.enqueuer
gcloud iam service-accounts add-iam-policy-binding $INVOKER --project=$PROJECT \
  --member=serviceAccount:$RUNTIME --role=roles/iam.serviceAccountUser
gcloud run services add-iam-policy-binding $SERVICE --region=$REGION \
  --member=serviceAccount:$INVOKER --role=roles/run.invoker

gcloud run services update $SERVICE --region=$REGION \
  --update-env-vars=DISPATCH=cloudtasks,SERVICE_URL=$URL,TASKS_QUEUE=incident-agent,TASKS_SA_EMAIL=$INVOKER
```

Check `GET $URL/health` — it should report `"dispatch":"cloudtasks"` and the queue depth. Use `/health`, not `/healthz`: Google's front end intercepts `/healthz` on `*.run.app` and never forwards it to the container.

`--max-instances=1` is required while the dedupe cooldown lives in process memory.

## Tests

```bash
python test_digest.py
```

Ten self-checks covering log clustering, label/alias/title routing, Grafana and PostHog payload parsing, auth (header, Bearer, Basic), stale-deploy wording, queue payload round-trip, and OIDC rejection. No credentials or network required.

## Limitations / next steps

Honest list — these are known, not hidden:

- **Dedupe is in-process**, so Cloud Run must stay at `--max-instances=1`. Moving the cooldown to Firestore or Redis would allow horizontal scaling.
- **Log filtering is substring-based**, so stack-trace continuation lines survive when the keyword only appears on the first line.
- **Only the newest revision is inspected**; an older deploy cannot be compared, and the changed-revision heuristic is time-based.
- **No code-context tier.** The commit SHA is surfaced, but the repo is not indexed, so the agent cannot cite the diff that caused the failure.
- **Frontend error volume** is published as a Cloud Monitoring gauge only when a frontend incident runs, so it goes stale instead of reporting zero if ingestion dies.
- **Thresholds are tuned by hand** — the alert rules, not the agent, decide what counts as an incident.

---

## 🤝 Contributing

1. Fork the repo
2. Create a feature branch (`git checkout -b feature/my-feature`)
3. Commit your changes
4. Open a Pull Request

> [!TIP]
> Run `python test_digest.py` and `python simulate.py` before opening a PR — the checks need no credentials, and the preview shows the exact Discord payload without posting it.

---

## 👨‍💻 Author

<div align="center">
  <img src="https://avatars.githubusercontent.com/AnimeshNilawar?s=120" alt="Animesh Nilawar" style="border-radius: 50%; border: 3px solid #0366d6;">

  **Animesh Nilawar**

  *Backend Developer & Microservices Enthusiast*

  [![GitHub](https://img.shields.io/badge/GitHub-AnimeshNilawar-black?style=for-the-badge&logo=github)](https://github.com/AnimeshNilawar)
  [![LinkedIn](https://img.shields.io/badge/LinkedIn-Connect-blue?style=for-the-badge&logo=linkedin)](https://in.linkedin.com/in/animesh-nilawar)
  [![Email](https://img.shields.io/badge/Email-Contact-red?style=for-the-badge&logo=gmail)](mailto:nilawaranimesh@gmail.com)

  ---

  💡 _Passionate about building scalable distributed systems and modern web applications_

</div>
