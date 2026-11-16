"""Shared shapes. Evidence is what we fetched; IncidentSummary is what the LLM returns."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class Incident(BaseModel):
    group_key: str
    source: Literal["grafana", "posthog"]
    title: str
    service: str | None = None
    status: Literal["firing", "resolved"] = "firing"
    starts_at: datetime | None = None
    links: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)


class LogCluster(BaseModel):
    signature: str
    count: int
    sample: str


class Deploy(BaseModel):
    revision: str
    created_at: datetime
    commit_sha: str | None = None
    minutes_before: int | None = None


class Evidence(BaseModel):
    logs: list[LogCluster] = Field(default_factory=list)
    deploy: Deploy | None = None
    frontend: list[dict] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)
    suppressed: int = 0


class IncidentSummary(BaseModel):
    """Constraines the LLM output. observed = cited facts, hypothesis = inference."""

    headline: str
    impact: str
    observed: list[str]
    hypothesis: str
    confidence: Literal["low", "medium", "high"]
    next_steps: list[str]
