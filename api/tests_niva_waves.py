"""Tests for the Jarvis master plan waves: ops (safe mode, flags), Telegram, audio replies, proactive delivery."""

from __future__ import annotations

import os
from datetime import datetime, time
from unittest import mock

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import (
    ChannelIdentity,
    NivaCompanionSettings,
    NivaFlagOverride,
    NivaPendingAction,
    NivaUsageDaily,
)
from api.niva.flags import clear_flag_cache, flag, safe_mode
from api.niva.services.channels.base import create_linking_code, verify_linking_code
from api.niva.services.channels.telegram import TelegramChannel, _sign, _split, to_telegram_html
from api.niva.services.queue import clear_claims
from api.niva.services.tts import spoken_version, to_spoken

User = get_user_model()
NO_TOKEN = {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_WEBHOOK_SECRET": "s3cret-token"}


def _set_flag(name: str, on: bool) -> None:
    NivaFlagOverride.objects.update_or_create(name=name, defaults={"enabled": on})
    clear_flag_cache()


class _Base(TestCase):
    def setUp(self):
        clear_flag_cache()
        clear_claims()
        cache.clear()
        self.user = User.objects.create_user("wave_u", password="x", first_name="Nex")

    def tearDown(self):
        clear_flag_cache()


class FlagsAndSafeModeTests(_Base):
    def test_db_override_beats_env(self):
        with mock.patch.dict(os.environ, {"NIVA_ADVISOR": "1"}):
            self.assertTrue(flag("NIVA_ADVISOR"))
            _set_flag("NIVA_ADVISOR", False)
            self.assertFalse(flag("NIVA_ADVISOR"))

    def test_safe_mode_blocks_writes_but_not_reads(self):
        from api.niva.services.tools.task_tools import task_create, task_list
        from api.niva.services.workflow import run_tool

        _set_flag("NIVA_SAFE_MODE", True)
        self.assertTrue(safe_mode())
        write = run_tool(
            "task_create", handler=task_create, user=self.user, message="add task buy milk",
            intent={"primary_intent": "task.create"},
        )
        self.assertFalse(write["ok"])
        self.assertEqual(write["workflow_reason"], "safe_mode")
        read = run_tool("task_list", handler=task_list, user=self.user, message="show tasks", intent={"primary_intent": "task.list"})
        self.assertNotEqual(read.get("workflow_reason"), "safe_mode")

    def test_safe_mode_drops_proactive(self):
        from api.niva.services.proactive.policy import should_send
        from api.niva.services.proactive.triggers import NudgeCandidate

        _set_flag("NIVA_SAFE_MODE", True)
        cand = NudgeCandidate(trigger_id="t", category="tasks", dedupe_key="k", priority="high", title="x", body="y")
        self.assertEqual(should_send(self.user, cand), (False, "safe_mode"))


class LinkingTests(_Base):
    def test_code_is_hashed_single_use_and_expires(self):
        code = create_linking_code(self.user, "telegram")
        self.assertEqual(len(code), 8)
        pa = NivaPendingAction.objects.get(kind="channel_link")
        self.assertNotIn(code, str(pa.payload))
        self.assertEqual(verify_linking_code("telegram", "111", code), self.user)
        self.assertIsNone(verify_linking_code("telegram", "222", code))

        code2 = create_linking_code(self.user, "telegram")
        pa = NivaPendingAction.objects.get(kind="channel_link")
        pa.payload = {**pa.payload, "expires_at": (timezone.now() - timezone.timedelta(minutes=1)).isoformat()}
        pa.save()
        self.assertIsNone(verify_linking_code("telegram", "333", code2))

    def test_guessing_is_blocked_after_five_failures(self):
        code = create_linking_code(self.user, "telegram")
        for _ in range(5):
            self.assertIsNone(verify_linking_code("telegram", "999", "WRONG123"))
        self.assertIsNone(verify_linking_code("telegram", "999", code))

    def test_relinking_deactivates_old_chat(self):
        verify_linking_code("telegram", "111", create_linking_code(self.user, "telegram"))
        verify_linking_code("telegram", "222", create_linking_code(self.user, "telegram"))
        active = list(ChannelIdentity.objects.filter(user=self.user, is_active=True).values_list("external_id", flat=True))
        self.assertEqual(active, ["222"])


@mock.patch.dict(os.environ, NO_TOKEN)
class TelegramWebhookTests(_Base):
    url = "/api/niva/channels/telegram/webhook"

    def setUp(self):
        super().setUp()
        _set_flag("NIVA_TELEGRAM", True)
        self.client = APIClient()

    def _post(self, body, secret="s3cret-token"):
        headers = {"HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN": secret} if secret else {}
        return self.client.post(self.url, body, format="json", **headers)

    def test_rejects_missing_or_wrong_secret(self):
        self.assertEqual(self._post({"update_id": 1}, secret="").status_code, 403)
        self.assertEqual(self._post({"update_id": 1}, secret="nope").status_code, 403)

    def test_dedupes_update_id_and_processes_once(self):
        with mock.patch("threading.Thread") as thread:
            self.assertEqual(self._post({"update_id": 77, "message": {}}).status_code, 200)
            res = self._post({"update_id": 77, "message": {}})
        self.assertTrue(res.json().get("duplicate"))
        self.assertEqual(thread.call_count, 1)

    def test_flag_off_swallows_updates(self):
        _set_flag("NIVA_TELEGRAM", False)
        with mock.patch("threading.Thread") as thread:
            self.assertEqual(self._post({"update_id": 5}).status_code, 200)
        thread.assert_not_called()


@mock.patch.dict(os.environ, NO_TOKEN)
class TelegramChannelTests(_Base):
    def _update(self, text, chat_id=4242, chat_type="private"):
        return {"update_id": 1, "message": {"chat": {"id": chat_id, "type": chat_type}, "from": {"username": "nex"}, "text": text}}

    def _link(self, chat_id="4242"):
        code = create_linking_code(self.user, "telegram")
        TelegramChannel().process_update(self._update(f"/start {code}"))
        return ChannelIdentity.objects.get(channel="telegram", external_id=chat_id)

    def test_unlinked_chat_gets_refusal_without_model_call(self):
        with mock.patch("api.niva.services.orchestrator.process_message", side_effect=AssertionError("no model")):
            out = TelegramChannel().process_update(self._update("what are my tasks?"))
            again = TelegramChannel().process_update(self._update("hello?"))
        self.assertFalse(out["ok"])
        self.assertIn("only chat with linked", out["reply"])
        self.assertTrue(again.get("silent"))

    def test_deep_link_start_links_and_stores_username(self):
        ident = self._link()
        self.assertEqual(ident.user, self.user)
        self.assertEqual(ident.display_hint, "@nex")

    def test_groups_and_non_text_are_ignored(self):
        self._link()
        self.assertEqual(TelegramChannel().process_update(self._update("hi", chat_type="group"))["ignored"], "group")
        upd = {"update_id": 2, "message": {"chat": {"id": 4242, "type": "private"}, "sticker": {}}}
        self.assertEqual(TelegramChannel().process_update(upd)["ignored"], "non_text")

    def test_chat_keeps_history_and_adds_confirm_buttons(self):
        ident = self._link()
        fake = {"reply": "Should I delete the memory about Anil?", "response_type": "permission_confirmation"}
        with mock.patch("api.niva.services.orchestrator.process_message", return_value=fake) as pm:
            out = TelegramChannel().process_update(self._update("forget Anil"))
        self.assertEqual(len(out["buttons"]), 2)
        self.assertEqual(pm.call_args.kwargs["history"][-1]["content"], "forget Anil")
        ident.refresh_from_db()
        self.assertEqual(len(ident.metadata["history"]), 2)
        self.assertIn("confirm", ident.metadata)

    def test_callback_signature_owner_and_single_use(self):
        ident = self._link()
        fake = {"reply": "Confirm?", "response_type": "permission_confirmation"}
        with mock.patch("api.niva.services.orchestrator.process_message", return_value=fake):
            out = TelegramChannel().process_update(self._update("delete it"))
        yes = out["buttons"][0]["data"]
        nonce = yes.split(":")[1]

        def cb(data, from_id="4242"):
            return {"update_id": 9, "callback_query": {"id": "c", "data": data, "from": {"id": from_id},
                                                       "message": {"message_id": 3, "chat": {"id": 4242}}}}

        ch = TelegramChannel()
        self.assertEqual(ch.process_update(cb(yes[:-1] + "0"))["reason"], "bad_signature")
        self.assertEqual(ch.process_update(cb(yes, from_id="555"))["reason"], "wrong_user")
        with mock.patch("api.niva.services.orchestrator.process_message", return_value={"reply": "Done."}) as pm:
            self.assertTrue(ch.process_update(cb(yes))["ok"])
            self.assertEqual(pm.call_args.args[0], "yes")
            self.assertEqual(ch.process_update(cb(yes))["reason"], "already_handled")
        self.assertEqual(_sign("4242", nonce, "y"), yes.split(":")[3])
        ident.refresh_from_db()
        self.assertNotIn("confirm", ident.metadata)

    def test_commands_pause_resume_audio_unlink(self):
        self._link()
        ch = TelegramChannel()
        ch.process_update(self._update("/pause"))
        self.assertFalse(NivaCompanionSettings.objects.get(user=self.user).proactive_enabled)
        ch.process_update(self._update("/resume"))
        self.assertTrue(NivaCompanionSettings.objects.get(user=self.user).proactive_enabled)
        ch.process_update(self._update("/audio on"))
        self.assertTrue(NivaCompanionSettings.objects.get(user=self.user).audio_reply_telegram)
        ch.process_update(self._update("/unlink"))
        self.assertFalse(ChannelIdentity.objects.filter(user=self.user, is_active=True).exists())

    def test_formatting_escapes_and_splits(self):
        html_out = to_telegram_html("**Hi** <script> & [docs](https://x.io)")
        self.assertEqual(html_out, '<b>Hi</b> &lt;script&gt; &amp; <a href="https://x.io">docs</a>')
        parts = _split(("word " * 400 + "\n\n") * 5)
        self.assertTrue(all(len(p) <= 3500 for p in parts))
        self.assertGreater(len(parts), 1)


class SpeechCleanupTests(TestCase):
    def test_to_spoken_strips_markup_links_emoji_and_reads_money(self):
        text = "## Plan\n- **Pay** ₹1,250 bill 🔥\n- See https://kseb.in\n```py\nx=1\n```\nGrowth 20% vs last week [1]"
        out = to_spoken(text)
        for bad in ("#", "**", "http", "🔥", "```", "[1]"):
            self.assertNotIn(bad, out)
        self.assertIn("1,250 rupees", out)
        self.assertIn("20 percent", out)
        self.assertIn("versus", out)
        self.assertIn("link in the chat", out)
        self.assertIn("code in the chat", out)

    def test_long_reply_is_summarized(self):
        spoken, summarized = spoken_version("This is a sentence about your day. " * 40)
        self.assertTrue(summarized)
        self.assertTrue(spoken.endswith("The full answer is in the chat."))
        self.assertLess(len(spoken), 420)


class AudioReplyTests(_Base):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_disabled_without_flag(self):
        res = self.client.post("/api/niva/tts", {"text": "hello"}, format="json")
        self.assertEqual(res.status_code, 403)

    @mock.patch("api.niva.services.tts.synthesize", return_value=(b"\x00\x00" * 24000 * 2, "audio/L16;codec=pcm;rate=24000"))
    def test_speaks_caches_and_counts_seconds(self, synth):
        _set_flag("NIVA_AUDIO_REPLIES", True)
        with self.settings(BASE_DIR=self._tmpdir()):
            res = self.client.post("/api/niva/tts", {"text": "Your **two** tasks are due today."}, format="json")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res["Content-Type"], "audio/wav")
            self.assertTrue(res.content.startswith(b"RIFF"))
            self.client.post("/api/niva/tts", {"text": "Your **two** tasks are due today."}, format="json")
        self.assertEqual(synth.call_count, 1)
        self.assertEqual(NivaUsageDaily.objects.get(user=self.user).audio_seconds, 2)

    def test_cap_returns_429(self):
        _set_flag("NIVA_AUDIO_REPLIES", True)
        with mock.patch.dict(os.environ, {"NIVA_CAP_AUDIO_SECONDS_PER_DAY": "1"}), self.settings(BASE_DIR=self._tmpdir()):
            res = self.client.post("/api/niva/tts", {"text": "word " * 60}, format="json")
        self.assertEqual(res.status_code, 429)

    def test_settings_expose_reply_modes(self):
        res = self.client.patch("/api/niva/settings", {"audioReplyWeb": True}, format="json")
        self.assertTrue(res.json()["settings"]["audioReplyWeb"])

    def _tmpdir(self):
        import tempfile

        return tempfile.mkdtemp()


@mock.patch.dict(os.environ, NO_TOKEN)
class ProactiveDeliveryTests(_Base):
    def setUp(self):
        super().setUp()
        _set_flag("NIVA_TELEGRAM", True)
        code = create_linking_code(self.user, "telegram")
        verify_linking_code("telegram", "4242", code)
        NivaCompanionSettings.objects.create(user=self.user, proactive_enabled=True)

    def _at(self, h, m=0):
        return timezone.make_aware(datetime.combine(timezone.localdate(), time(h, m)))

    def test_default_quiet_hours_hold_night_pushes(self):
        from api.niva.services.proactive.delivery import push_to_channels

        self.assertEqual(push_to_channels(self.user, "hi", kind="t", now=self._at(23, 15))["reason"], "quiet_hours")
        self.assertEqual(push_to_channels(self.user, "hi", kind="t", now=self._at(10))["reason"], "ok")

    def test_daily_cap_dedupe_and_pause(self):
        from api.niva.services.proactive.delivery import push_to_channels

        noon = self._at(12)
        self.assertEqual(push_to_channels(self.user, "a", kind="t", dedupe_key="x", now=noon)["reason"], "ok")
        self.assertEqual(push_to_channels(self.user, "a", kind="t", dedupe_key="x", now=noon)["reason"], "duplicate")
        push_to_channels(self.user, "b", kind="t", now=noon)
        push_to_channels(self.user, "c", kind="t", now=noon)
        self.assertEqual(push_to_channels(self.user, "d", kind="t", now=noon)["reason"], "daily_cap")
        NivaCompanionSettings.objects.filter(user=self.user).update(proactive_enabled=False)
        self.assertEqual(push_to_channels(self.user, "e", kind="t", now=noon)["reason"], "paused")


class DeleteRegistryTests(_Base):
    def test_every_user_owned_niva_model_is_deleted(self):
        from api.niva.services.personalization import niva_user_models

        registered = set(niva_user_models())
        missing = []
        for model in apps.get_app_config("api").get_models():
            if not model.__name__.startswith(("Niva", "Channel")):
                continue
            if any(getattr(f, "related_model", None) is User and f.name == "user" for f in model._meta.fields):
                if model not in registered:
                    missing.append(model.__name__)
        self.assertEqual(missing, [])

    @override_settings()
    def test_health_is_minimal_without_token(self):
        res = APIClient().get("/api/niva/health")
        self.assertEqual(res.json(), {"ok": True})
        with mock.patch.dict(os.environ, {"NIVA_HEALTH_TOKEN": "h"}):
            res = APIClient().get("/api/niva/health", HTTP_AUTHORIZATION="Bearer h")
        self.assertIn("database", res.json())
