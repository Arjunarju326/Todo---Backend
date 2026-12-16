"""Contacts connector: import names/aliases/birthdays and link to NivaEntity."""

from __future__ import annotations

from datetime import date
from typing import Any

from django.utils.dateparse import parse_date

from api.niva.services.memory.graph import resolve_or_create_entity


def import_contacts(user, contacts: list[dict[str, Any]], *, provider: str = "contacts") -> int:
    from api.models import ContactRef

    count = 0
    for c in contacts or []:
        name = str(c.get("name") or "").strip()[:160]
        ext_id = str(c.get("external_id") or name.lower()).strip()[:160]
        if not name or not ext_id:
            continue
        bday_raw = c.get("birthday")
        bday = bday_raw if isinstance(bday_raw, date) else parse_date(str(bday_raw or ""))
        attrs = {"birthday": bday.strftime("%m-%d")} if bday else {}
        ent, _ = resolve_or_create_entity(
            user,
            kind="person",
            name=name,
            aliases=c.get("aliases") if isinstance(c.get("aliases"), list) else [],
            attributes=attrs,
            sensitivity="private",
        )
        ContactRef.objects.update_or_create(
            user=user,
            provider=provider,
            external_id=ext_id,
            defaults={
                "name": name,
                "aliases": list(c.get("aliases") or []),
                "birthday": bday,
                "entity": ent,
            },
        )
        count += 1
    return count
