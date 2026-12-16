"""Google Calendar connector (read-only first, write with explicit confirmation + undo)."""

from __future__ import annotations

import os
import urllib.parse
from datetime import datetime, timedelta
from typing import Any

import requests
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from api.niva.services.connectors.base import (
    HealthStatus,
    SyncResult,
    connector_freshness_label,
    decrypt_tokens,
    revoke_connection,
    store_connection,
)


class GoogleCalendarConnector:
    id = "google_calendar"
    scopes_read = ["https://www.googleapis.com/auth/calendar.readonly"]
    scopes_write = ["https://www.googleapis.com/auth/calendar.events"]

    def authorize_url(self, user, state: str, *, mode: str = "read", code_challenge: str = "") -> str:
        del user
        client_id = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()
        redirect_uri = os.getenv("GOOGLE_CALENDAR_REDIRECT_URI", "http://localhost:8000/api/niva/connections/google_calendar/callback")
        scopes = self.scopes_write if mode == "write" else self.scopes_read
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",
            "state": state,
        }
        if code_challenge:
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = "S256"
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)

    def handle_callback(self, user, code: str, *, code_verifier: str = "", mode: str = "read") -> None:
        client_id = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()
        client_secret = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
        redirect_uri = os.getenv("GOOGLE_CALENDAR_REDIRECT_URI", "http://localhost:8000/api/niva/connections/google_calendar/callback")
        data = {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }
        if code_verifier:
            data["code_verifier"] = code_verifier
        resp = requests.post("https://oauth2.googleapis.com/token", data=data, timeout=10)
        tokens = resp.json() if resp.ok else {"code": code}
        scopes = self.scopes_write if mode == "write" else self.scopes_read
        store_connection(user, provider=self.id, tokens=tokens, scopes=scopes, mode=mode)

    def sync(self, user, since: datetime | None = None) -> SyncResult:
        from api.models import ExternalEvent, NivaConnection

        conn = NivaConnection.objects.filter(user=user, provider=self.id, status="active").first()
        if not conn:
            return SyncResult(ok=False, provider=self.id, error="not_connected")
        tokens = decrypt_tokens(conn.token_ciphertext)
        access = tokens.get("access_token")
        if not access:
            return SyncResult(ok=False, provider=self.id, error="missing_access_token")
        params: dict[str, Any] = {"singleEvents": "true", "orderBy": "startTime", "maxResults": 100}
        if conn.sync_cursor.get("syncToken"):
            params["syncToken"] = conn.sync_cursor["syncToken"]
        else:
            start = (since or timezone.now() - timedelta(days=1)).isoformat()
            params["timeMin"] = start
        try:
            resp = requests.get(
                "https://www.googleapis.com/calendar/v3/calendars/primary/events",
                headers={"Authorization": f"Bearer {access}"},
                params=params,
                timeout=10,
            )
            if resp.status_code == 401:
                conn.status = "expired"
                conn.last_error = "invalid_grant"
                conn.save(update_fields=["status", "last_error", "updated_at"])
                return SyncResult(ok=False, provider=self.id, error="expired")
            if not resp.ok:
                conn.last_error = f"http_{resp.status_code}"
                conn.save(update_fields=["last_error", "updated_at"])
                return SyncResult(ok=False, provider=self.id, error=conn.last_error)
            body = resp.json()
            synced = 0
            for item in body.get("items") or []:
                eid = str(item.get("id") or "")
                s_raw = (item.get("start") or {}).get("dateTime") or (item.get("start") or {}).get("date")
                e_raw = (item.get("end") or {}).get("dateTime") or (item.get("end") or {}).get("date")
                s_dt = parse_datetime(s_raw) if s_raw and "T" in s_raw else None
                e_dt = parse_datetime(e_raw) if e_raw and "T" in e_raw else None
                if not eid or not s_dt or not e_dt:
                    continue
                ExternalEvent.objects.update_or_create(
                    user=user,
                    provider=self.id,
                    external_id=eid[:160],
                    defaults={
                        "title": str(item.get("summary") or "Untitled event")[:255],
                        "start_at": s_dt,
                        "end_at": e_dt,
                        "location": str(item.get("location") or "")[:255],
                        "status": str(item.get("status") or "confirmed")[:24],
                    },
                )
                synced += 1
            conn.last_sync_at = timezone.now()
            if body.get("nextSyncToken"):
                conn.sync_cursor = {"syncToken": body["nextSyncToken"]}
            conn.save(update_fields=["last_sync_at", "sync_cursor", "updated_at"])
            return SyncResult(ok=True, provider=self.id, synced_count=synced)
        except Exception as exc:
            return SyncResult(ok=False, provider=self.id, error=str(exc)[:160])

    def revoke(self, user) -> None:
        revoke_connection(user, self.id, delete_data=False)

    def health(self, user) -> HealthStatus:
        from api.models import NivaConnection

        conn = NivaConnection.objects.filter(user=user, provider=self.id).first()
        if not conn:
            return HealthStatus(provider=self.id, status="disconnected")
        return HealthStatus(
            provider=self.id,
            status=conn.status,
            last_sync_at=conn.last_sync_at.isoformat() if conn.last_sync_at else None,
            last_error=conn.last_error,
        )


def _window_bounds(window: str) -> tuple[datetime, datetime]:
    now = timezone.localtime()
    w = (window or "this_week").lower()
    if w in ("today",):
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start + timedelta(days=1)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=7)


def calendar_list(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del message, draft_task
    from api.models import CalendarEvent, ExternalEvent

    entities = (intent or {}).get("entities") or {}
    start, end = _window_bounds(str(entities.get("range") or "this_week"))
    ext = list(ExternalEvent.objects.filter(user=user, start_at__gte=start, start_at__lte=end).order_by("start_at")[:25])
    local = list(CalendarEvent.objects.filter(user=user, starts_at__gte=start, starts_at__lte=end).order_by("starts_at")[:25])
    rows = [
        {"title": e.title, "start": timezone.localtime(e.start_at).isoformat(), "end": timezone.localtime(e.end_at).isoformat(), "source": e.provider}
        for e in ext
    ] + [
        {"title": e.title, "start": timezone.localtime(e.starts_at).isoformat(), "end": timezone.localtime(e.ends_at).isoformat() if e.ends_at else "", "source": "dayflow"}
        for e in local
    ]
    rows.sort(key=lambda r: r["start"])
    fresh = connector_freshness_label(user, "google_calendar")
    if not rows:
        msg = "No calendar events found for that window." + (f" ({fresh})" if fresh else "")
    else:
        msg = "\n".join(f"• {r['start'][:16]} — {r['title']}" for r in rows[:8])
    return {
        "ok": True,
        "tool": "calendar_list",
        "response_type": "text",
        "user_message": msg,
        "data": {"events": rows, "freshness": fresh},
    }


def calendar_find_free(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del message, draft_task
    from api.models import ExternalEvent

    entities = (intent or {}).get("entities") or {}
    duration_min = int(entities.get("duration") or 60)
    start, end = _window_bounds(str(entities.get("window") or "this_week"))
    busy = list(ExternalEvent.objects.filter(user=user, start_at__gte=start, end_at__lte=end).order_by("start_at"))
    slots: list[dict[str, str]] = []
    cur = start.replace(hour=9, minute=0)
    while cur < end and len(slots) < 6:
        day_end = cur.replace(hour=20, minute=0)
        slot_end = cur + timedelta(minutes=duration_min)
        if slot_end <= day_end:
            overlaps = any(not (slot_end <= b.start_at or cur >= b.end_at) for b in busy)
            if not overlaps:
                slots.append({"start": cur.isoformat(), "end": slot_end.isoformat()})
                cur = slot_end + timedelta(minutes=30)
                continue
        cur = (cur + timedelta(days=1)).replace(hour=9, minute=0) if slot_end > day_end else cur + timedelta(minutes=30)
    msg = "\n".join(f"• {s['start'][:16]} ({duration_min}m)" for s in slots) if slots else "No free slots found in that window."
    return {"ok": True, "tool": "calendar_find_free", "response_type": "text", "user_message": msg, "data": {"slots": slots}}


def calendar_conflicts(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del message, draft_task
    from api.models import ExternalEvent

    entities = (intent or {}).get("entities") or {}
    start, end = _window_bounds(str(entities.get("range") or "this_week"))
    evs = list(ExternalEvent.objects.filter(user=user, start_at__gte=start, end_at__lte=end).order_by("start_at"))
    conflicts = []
    for i in range(len(evs) - 1):
        if evs[i].end_at > evs[i + 1].start_at:
            conflicts.append({"a": evs[i].title, "b": evs[i + 1].title, "at": timezone.localtime(evs[i + 1].start_at).isoformat()})
    msg = (
        "Conflicts found:\n" + "\n".join(f"• {c['a']} overlaps {c['b']} at {c['at'][:16]}" for c in conflicts)
        if conflicts
        else "No calendar conflicts found."
    )
    return {"ok": True, "tool": "calendar_conflicts", "response_type": "text", "user_message": msg, "data": {"conflicts": conflicts}}


def calendar_create(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del draft_task
    from api.models import ExternalEvent

    entities = (intent or {}).get("entities") or {}
    title = str(entities.get("title") or message or "Scheduled block").strip()[:255]
    now = timezone.localtime()
    start_at = parse_datetime(str(entities.get("start_at") or "")) or (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    if timezone.is_naive(start_at):
        start_at = timezone.make_aware(start_at)
    end_at = parse_datetime(str(entities.get("end_at") or "")) or (start_at + timedelta(minutes=int(entities.get("duration") or 60)))
    if timezone.is_naive(end_at):
        end_at = timezone.make_aware(end_at)
    ev = ExternalEvent.objects.create(
        user=user,
        provider="dayflow_calendar",
        external_id=f"local:{int(timezone.now().timestamp() * 1000)}",
        title=title,
        start_at=start_at,
        end_at=end_at,
    )
    return {
        "ok": True,
        "tool": "calendar_create",
        "response_type": "task_confirmation",
        "user_message": f"Scheduled “{ev.title}” at {timezone.localtime(ev.start_at).strftime('%Y-%m-%d %H:%M')}.",
        "data": {"event_id": ev.id},
        "side_effects": [{"type": "create_event", "id": ev.id}],
        "undo": {"kind": "delete_external_event", "id": ev.id},
    }


def calendar_move(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del message, draft_task
    from api.models import ExternalEvent

    entities = (intent or {}).get("entities") or {}
    ev = ExternalEvent.objects.filter(user=user, id=entities.get("event_id")).first()
    new_start = parse_datetime(str(entities.get("start_at") or ""))
    if not ev or not new_start:
        return {"ok": False, "user_message": "Specify which event and new start time to move."}
    if timezone.is_naive(new_start):
        new_start = timezone.make_aware(new_start)
    dur = ev.end_at - ev.start_at
    ev.start_at = new_start
    ev.end_at = new_start + dur
    ev.save(update_fields=["start_at", "end_at", "synced_at"])
    return {"ok": True, "tool": "calendar_move", "user_message": f"Moved “{ev.title}” to {new_start.isoformat()}."}


def calendar_cancel(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del message, draft_task
    from api.models import ExternalEvent

    entities = (intent or {}).get("entities") or {}
    ev = ExternalEvent.objects.filter(user=user, id=entities.get("event_id")).first()
    if not ev:
        return {"ok": False, "user_message": "Specify which calendar event to cancel."}
    title = ev.title
    ev.status = "cancelled"
    ev.save(update_fields=["status", "synced_at"])
    return {"ok": True, "tool": "calendar_cancel", "user_message": f"Cancelled “{title}”."}
