"""One Gemini call. If it fails, fall back to a deterministic summary — never silence."""

import os

from models import Evidence, Incident, IncidentSummary

MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
LOCATION = os.getenv("GCP_REGION", "asia-south1")

SYSTEM = """You are an on-call incident analyst. You receive evidence about one
production incident. Write a summary for an engineer who just got paged and has
30 seconds.

Rules:
- `observed` may only contain facts present in the evidence, each naming its
  source (log, deploy, posthog).
- `hypothesis` is your single best causal guess. It is inference, not fact.
- Set `confidence` low unless the evidence actually supports the guess.
- Never invent services, commits, numbers, or error messages.
- A deploy shortly before the first error is the strongest signal; say so plainly.
- Be terse. No preamble, no apologies, no restating the title."""


def _prompt(incident: Incident, evidence: Evidence) -> str:
    lines = [
        f"Alert: {incident.title}",
        f"Service: {incident.service}",
        f"Status: {incident.status}",
        f"Started: {incident.starts_at}",
        f"Alert annotations: {incident.annotations}",
    ]
    if evidence.deploy:
        d = evidence.deploy
        lines.append(
            f"Latest deploy: {d.revision} at {d.created_at} "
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
    if evidence.failures:
        lines.append(f"\nCollectors that failed (mention nothing about them): {evidence.failures}")
    return "\n".join(lines)


def summarize(incident: Incident, evidence: Evidence) -> IncidentSummary:
    try:
        from google import genai
        from google.genai import types

        # API key is the easy local path; Vertex AI is the right path on Cloud Run
        # (no key to rotate, uses the service account).
        if os.getenv("GEMINI_API_KEY"):
            client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        else:
            client = genai.Client(
                vertexai=True,
                project=os.getenv("GCP_PROJECT", "micuppa"),
                location=LOCATION,
            )
        response = client.models.generate_content(
            model=MODEL,
            contents=_prompt(incident, evidence),
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM,
                response_mime_type="application/json",
                response_schema=IncidentSummary,
                temperature=0.2,
            ),
        )
        return IncidentSummary.model_validate_json(response.text)
    except Exception as exc:
        return _fallback(incident, evidence, f"{type(exc).__name__}")


def _fallback(incident: Incident, evidence: Evidence, reason: str) -> IncidentSummary:
    """No LLM? Still post the evidence. Observed facts, hypothesis left empty."""
    observed = []
    if evidence.deploy:
        d = evidence.deploy
        observed.append(
            f"deploy {d.revision} at {d.created_at} ({d.minutes_before} min before), commit {d.commit_sha}"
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
