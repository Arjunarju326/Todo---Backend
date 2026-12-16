"""Deterministic CSV/bank statement import + Transaction deduplication (zero third-party risk)."""

from __future__ import annotations

import csv
import hashlib
import io
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from api.niva.services.finance import parse_category_from_message


def import_bank_csv(user, csv_text: str, *, provider: str = "bank_csv") -> dict[str, Any]:
    """Parse bank CSV (date, description/merchant, amount[, type]) into ExternalTransaction + Transaction."""
    from api.models import ExternalTransaction, Transaction, TransactionType

    reader = csv.DictReader(io.StringIO((csv_text or "").strip()))
    imported = 0
    deduped = 0
    for row in reader:
        raw_amt = str(row.get("amount") or row.get("Amount") or "").replace(",", "").strip()
        try:
            amt = abs(Decimal(raw_amt))
        except (InvalidOperation, ValueError):
            continue
        if amt <= 0:
            continue
        merchant = str(row.get("merchant") or row.get("description") or row.get("Description") or "Bank entry").strip()[:200]
        raw_date = str(row.get("date") or row.get("Date") or "").strip()
        dt = parse_datetime(raw_date)
        if not dt:
            d = parse_date(raw_date)
            dt = timezone.make_aware(timezone.datetime.combine(d, timezone.datetime.min.time())) if d else timezone.now()
        if timezone.is_naive(dt):
            dt = timezone.make_aware(dt)

        raw_type = str(row.get("type") or row.get("Type") or "").upper()
        tx_type = TransactionType.INCOME if "CR" in raw_type or "INC" in raw_type else TransactionType.EXPENSE
        cat = parse_category_from_message(merchant) or "OTHER"
        ext_id = hashlib.sha256(f"{dt.date()}|{amt}|{merchant}".encode("utf-8")).hexdigest()[:32]

        ExternalTransaction.objects.update_or_create(
            user=user,
            provider=provider,
            external_id=ext_id,
            defaults={
                "amount": amt,
                "merchant": merchant,
                "category_guess": cat,
                "tx_type": tx_type,
                "posted_at": dt,
            },
        )
        # Dedupe against existing Transaction (amount + title + within 1 day)
        dup = Transaction.objects.filter(
            user=user,
            amount=amt,
            title__iexact=merchant,
            date__gte=dt - timedelta(days=1),
            date__lte=dt + timedelta(days=1),
        ).exists()
        if dup:
            deduped += 1
            continue
        Transaction.objects.create(
            user=user,
            title=merchant,
            amount=amt,
            type=tx_type,
            category=cat,
            date=dt,
        )
        imported += 1
    return {"ok": True, "imported": imported, "deduped": deduped}
