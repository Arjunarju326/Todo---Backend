import os
import time
from concurrent.futures import ThreadPoolExecutor

from django.core.management.base import BaseCommand, CommandError

from api.niva.services.channels.telegram import bot_api

COMMANDS = [
    ("tasks", "Pending and overdue tasks"),
    ("brief", "Today's briefing"),
    ("loops", "Open loops Niva is tracking"),
    ("research", "Research a topic"),
    ("forget", "Forget a memory"),
    ("audio", "Voice replies on or off"),
    ("pause", "Pause proactive messages"),
    ("resume", "Resume proactive messages"),
    ("unlink", "Disconnect this chat"),
    ("help", "What Niva can do"),
]

ALLOWED_UPDATES = ["message", "callback_query"]


class Command(BaseCommand):
    help = (
        "Manage the Telegram bot: set (webhook + commands) | info | delete | "
        "poll (long polling, for servers without https). Needs TELEGRAM_BOT_TOKEN."
    )

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["set", "info", "delete", "poll"])
        parser.add_argument("--url", default="", help="Public base URL, e.g. https://example.com")
        parser.add_argument("--drop-pending", action="store_true")

    def handle(self, *args, action, url, drop_pending, **opts):
        if not os.getenv("TELEGRAM_BOT_TOKEN", "").strip():
            raise CommandError("TELEGRAM_BOT_TOKEN is not set")
        if action == "info":
            info = bot_api("getWebhookInfo", {}).get("result") or {}
            for key in ("url", "pending_update_count", "last_error_date", "last_error_message", "max_connections"):
                self.stdout.write(f"{key}: {info.get(key)}")
            me = bot_api("getMe", {}).get("result") or {}
            self.stdout.write(f"bot: @{me.get('username')}")
            return
        if action == "delete":
            self.stdout.write(str(bot_api("deleteWebhook", {"drop_pending_updates": drop_pending}).get("ok")))
            return
        if action == "poll":
            self._poll(drop_pending)
            return
        secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
        base = (url or os.getenv("PUBLIC_BASE_URL", "")).rstrip("/")
        if not secret or not base.startswith("https://"):
            raise CommandError("Need TELEGRAM_WEBHOOK_SECRET and an https --url (or PUBLIC_BASE_URL)")
        res = bot_api(
            "setWebhook",
            {
                "url": f"{base}/api/niva/channels/telegram/webhook",
                "secret_token": secret,
                "allowed_updates": ALLOWED_UPDATES,
                "max_connections": 10,
                "drop_pending_updates": drop_pending,
            },
        )
        self.stdout.write(f"setWebhook ok={res.get('ok')} {res.get('description', '')}")
        self._set_commands()

    def _set_commands(self):
        cmds = bot_api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS]})
        self.stdout.write(f"setMyCommands ok={cmds.get('ok')}")

    def _poll(self, drop_pending: bool):
        from api.niva.jarvis_views import _process_telegram_update, _telegram_enabled
        from api.niva.services.queue import claim_once

        # getUpdates is refused while a webhook is set.
        bot_api("deleteWebhook", {"drop_pending_updates": drop_pending})
        self._set_commands()
        self.stdout.write("polling…")
        self.stdout.flush()
        offset = None
        pool = ThreadPoolExecutor(max_workers=4)
        while True:
            if not _telegram_enabled():
                time.sleep(15)
                continue
            payload = {"timeout": 50, "allowed_updates": ALLOWED_UPDATES}
            if offset is not None:
                payload["offset"] = offset
            res = bot_api("getUpdates", payload, retries=1, timeout=60)
            if not res.get("ok"):
                if res.get("http_status") == 401:
                    raise CommandError("Telegram rejected the bot token")
                time.sleep(5)
                continue
            for update in res.get("result") or []:
                update_id = int(update.get("update_id") or 0)
                offset = update_id + 1
                if claim_once(f"tg:update:{update_id}", ttl=86400 * 2):
                    pool.submit(_process_telegram_update, update)
