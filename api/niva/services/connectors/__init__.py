from .bank_csv import import_bank_csv
from .base import Connector, HealthStatus, SyncResult, decrypt_tokens, encrypt_tokens, new_pkce_pair, revoke_connection, store_connection
from .contacts import import_contacts
from .gmail import GmailConnector, gmail_create_draft, gmail_list_needs_reply, gmail_summarize_thread
from .google_calendar import (
    GoogleCalendarConnector,
    calendar_cancel,
    calendar_conflicts,
    calendar_create,
    calendar_find_free,
    calendar_list,
    calendar_move,
)
from .health import ingest_health_daily

CONNECTOR_REGISTRY = {
    "google_calendar": GoogleCalendarConnector(),
    "gmail": GmailConnector(),
}

__all__ = [
    "CONNECTOR_REGISTRY",
    "Connector",
    "GmailConnector",
    "GoogleCalendarConnector",
    "HealthStatus",
    "SyncResult",
    "calendar_cancel",
    "calendar_conflicts",
    "calendar_create",
    "calendar_find_free",
    "calendar_list",
    "calendar_move",
    "decrypt_tokens",
    "encrypt_tokens",
    "gmail_create_draft",
    "gmail_list_needs_reply",
    "gmail_summarize_thread",
    "import_bank_csv",
    "import_contacts",
    "ingest_health_daily",
    "new_pkce_pair",
    "revoke_connection",
    "store_connection",
]
