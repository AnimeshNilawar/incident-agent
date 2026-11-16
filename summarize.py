"""One LLM call, with a model fallback chain. Deterministic summary if all fail.

The endpoint is Gemini's OpenAI-compatible surface, so plain requests is enough
and google-genai is not a dependency.

Fallback is not optional here: on 2026-11-16 `gemini-3.8-flash` read-timed-out
and `gemini-3.7-flash` / `gemini-flash-latest` returned 503 "high demand" within
the same minute. Gemini 3 models also emit thinking tokens, hence max_tokens=2048.
"""

import json
import os

import requests

from models import Evidence, Incident, IncidentSummary
from tz import to_display

BASE_URL = os.getenv(
    "LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/"
).rstrip("/")
MODELS = [os.getenv("LLM_MODEL", "gemini-3.8-flash")] + [
    m.strip()
    for m in os.getenv("LLM_FALLBACK_MODELS", "gemini-3.6-flash,gemini-flash-lite-latest").split(",")
    if m.strip()
]
TIMEOUT = int(os.getenv("LLM_TIMEOUT", "90"))

SYSTEM = """You are an on-call incident analyst. You receive evidence about one
production incident. Write a summary for an engineer who just got paged and has
30 seconds.

Rules:
- `observed` may only contain facts present in the evidence, each naming its
  source (log, deploy, posthog).
- `hypothesis` is your single best causal guess. It is inference, not fact.
- Never invent services, commits, numbers, or error messages.
- A deploy shortly before the first error is the strongest signal; say so plainly.
- A deploy more than ~3 hours before the alert is NOT a likely cause. Call it
  background context, not the trigger, and do not let it raise confidence.
- Be terse. No preamble, no apologies, no restating the title.
- `headline` must be under 80 characters and must NOT repeat the service name.

Confidence calibration — this matters more than sounding certain:
- `high` requires a log line or metric that directly ties the failure to the change.
- A deploy timestamp alone is NEVER enough for `high`. Correlation caps it at `medium`.
- If the only log clusters are telemetry/export/retry/health-check noise, say the
  evidence is inconclusive and use `low`. Do not dress up noise as a cause.
- If evidence is thin because collectors failed, prefer `low`.

Return a JSON object with keys: headline, impact, observed (array of strings),
hypothesis, confidence (low|medium|high), next_steps (array of strings)."""


def _prompt(incident: Incident, evidence: Evidence) -> str:
    lines = [
        f"Alert: {incident.title}",
        f"Service: {incident.service}",
        f"Status: {incident.status}",
        f"Started: {to_display(incident.starts_at)}",
        f"Alert annotations: {incident.annotations}",
    ]
    if evidence.deploy:
        d = evidence.deploy
        lines.append(
            f"Latest deploy: {d.revision} at {to_display(d.created_at)} "
            f"({d.minutes_before} min before the alert), commit {d.commit_sha}"
        )
    if evidence.logs:
        lines.append("\nTop error log clusters (count | line):")
        lines += [f"{c.count} | {c.sample}" for c in evidence.logs]
    if evidence.frontend:
        lines.append("\nFrontend exceptions (PostHog):")
        lines += [
            f"{r.get('count')} | {r.get('type')}: {r.get('message')} | page {r.get('page')}"
            f" | first {r.get('first')}"
            for r in evidence.frontend[:10]
        ]
    if evidence.suppressed:
        lines.append(
            f"\n{evidence.suppressed} log lines were suppressed as telemetry/export noise."
        )
    if evidence.failures:
        lines.append(f"\nCollectors that failed (say nothing about them): {evidence.failures}")
    return "\n".join(lines)


def _json_only(text: str) -> str:
    """Models sometimes wrap JSON in fences despite json_object mode."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        text = text[4:] if text.lower().startswith("json") else text
    start, end = text.find("{"), text.rfind("}")
    return text[start : end + 1] if start != -1 and end != -1 else text


def _call(model: str, prompt: str) -> str:
    response = requests.post(
        f"{BASE_URL}/chat/completions",
        headers={
            "Authorization": f"Bearer {os.environ['LLM_API_KEY']}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
            "max_tokens": 2048,
        },
        timeout=TIMEOUT,
    )
    if not response.ok:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:120]}")
    return response.json()["choices"][0]["message"]["content"]


def summarize(incident: Incident, evidence: Evidence) -> IncidentSummary:
    prompt = _prompt(incident, evidence)
    last = "no models configured"
    for model in MODELS:
        try:
            text = _json_only(_call(model, prompt))
        except Exception as exc:
            last = f"{model}: {type(exc).__name__}"
            print(f"llm: {model} failed ({type(exc).__name__}), trying next", flush=True)
            continue
        try:
            summary = IncidentSummary.model_validate_json(text)
        except Exception as exc:
            last = f"{model}: unusable json"
            print(f"llm: {model} returned unusable json ({type(exc).__name__}), trying next", flush=True)
            continue
        print(f"llm: {model} answered", flush=True)
        return summary
    return _fallback(incident, evidence, last)


def _fallback(incident: Incident, evidence: Evidence, reason: str) -> IncidentSummary:
    """No LLM? Still post the evidence. Observed facts, hypothesis left empty."""
    observed = []
    if evidence.deploy:
        d = evidence.deploy
        observed.append(
            f"deploy {d.revision} at {to_display(d.created_at)} "
            f"({d.minutes_before} min before), commit {d.commit_sha}"
        )
    observed += [f"log x{c.count}: {c.signature}" for c in evidence.logs[:5]]
    observed += [
        f"posthog x{r.get('count')}: {r.get('type')} {r.get('message')} on {r.get('page')}"
        for r in evidence.frontend[:5]
    ]
    return IncidentSummary(
        headline=incident.title,
        impact="unknown (analysis unavailable)",
        observed=observed or ["no evidence collected"],
        hypothesis=f"not generated ({reason}); read the evidence directly",
        confidence="low",
        next_steps=["open the Grafana link", "check the deploy"],
    )
