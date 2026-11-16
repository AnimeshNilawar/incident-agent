"""Render timestamps in the team's timezone instead of UTC.

Everything is stored and compared in UTC; only the human-facing strings are
converted. Change with DISPLAY_TZ (default Asia/Kolkata = IST).
"""

import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo(os.getenv("DISPLAY_TZ", "Asia/Kolkata"))


def to_display(value: datetime | None) -> str:
    if value is None:
        return "unknown"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(TZ).strftime("%d %b %H:%M %Z")
