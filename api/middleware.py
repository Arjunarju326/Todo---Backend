"""Request middleware for Dayflow."""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone


# Don't write the DB on every API hit — refresh at most every 2 minutes.
_ACTIVITY_TOUCH_SECONDS = 120


class LastActivityMiddleware:
    """Stamp UserSettings.last_activity_at for authenticated API users."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        try:
            self._touch(request)
        except Exception:
            pass
        return response

    def _touch(self, request) -> None:
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return
        if not getattr(user, "is_active", True):
            return

        path = (getattr(request, "path", "") or "").lower()
        if path.startswith("/static") or path.startswith("/media"):
            return

        now = timezone.now()
        session = getattr(request, "session", None)
        if session is not None:
            prev = session.get("_last_activity_touch")
            if prev:
                try:
                    if (now.timestamp() - float(prev)) < _ACTIVITY_TOUCH_SECONDS:
                        return
                except (TypeError, ValueError):
                    pass

        from api.models import UserSettings

        threshold = now - timedelta(seconds=_ACTIVITY_TOUCH_SECONDS)
        updated = (
            UserSettings.objects.filter(user=user)
            .filter(Q(last_activity_at__isnull=True) | Q(last_activity_at__lt=threshold))
            .update(last_activity_at=now)
        )

        if updated == 0 and not UserSettings.objects.filter(user=user).exists():
            UserSettings.objects.create(user=user, last_activity_at=now)

        if session is not None:
            session["_last_activity_touch"] = now.timestamp()
            try:
                session.modified = True
            except Exception:
                pass
