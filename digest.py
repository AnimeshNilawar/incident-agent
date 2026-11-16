"""Log clustering: 500 raw lines in, a dozen signatures out.

Replacing the volatile parts (ids, timestamps, numbers) is what makes distinct
occurrences of the same fault collapse into one row. `sample` keeps the original
line so nothing is lost for the reader.
"""

import re
from collections import defaultdict

from models import LogCluster

_SUBS = [
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<uuid>"),
    (re.compile(r"\b0x[0-9a-f]+\b", re.I), "<hex>"),
    (re.compile(r"\b[0-9a-f]{16,}\b", re.I), "<hex>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<ip>"),
    (re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?"), "<ts>"),
    (re.compile(r"\b\d+\b"), "<n>"),
]


def signature(text: str) -> str:
    for pattern, replacement in _SUBS:
        text = pattern.sub(replacement, text)
    return re.sub(r"\s+", " ", text).strip()[:200]


def cluster_logs(entries: list[str], limit: int = 12) -> list[LogCluster]:
    groups: dict[str, list[str]] = defaultdict(list)
    for entry in entries:
        groups[signature(entry)].append(entry)
    clusters = [
        LogCluster(signature=key, count=len(values), sample=values[0][:400])
        for key, values in groups.items()
    ]
    clusters.sort(key=lambda c: c.count, reverse=True)
    return clusters[:limit]
