"""Daily health aggregate connector (sensitivity=restricted, never diagnostic)."""

from __future__ import annotations

from datetime import date
from typing import Any

from django.utils.dateparse import parse_date


def ingest_health_daily(user, rows: list[dict[str, Any]], *, provider: str = "health_connect") -> int:
    from api.models import HealthDaily

    count = 0
    for r in rows or []:
        day_val = r.get("day") or r.get("date")
        d = day_val if isinstance(day_val, date) else parse_date(str(day_val or ""))
        if not d:
            continue
        HealthDaily.objects.update_or_create(
            user=user,
            provider=provider,
            day=d,
            defaults={
                "steps": max(0, int(r.get("steps") or 0)),
                "sleep_minutes": max(0, int(r.get("sleep_minutes") or 0)),
                "hr_avg": int(r["hr_avg"]) if r.get("hr_avg") is not None else None,
                "workouts": list(r.get("workouts") or []),
                "sensitivity": "restricted",
            },
        )
        count += 1
    return count
