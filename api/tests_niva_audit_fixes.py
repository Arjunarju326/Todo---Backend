"""Regression tests for Niva 3.0 live-audit fixes (Fix A through Fix H)."""

from __future__ import annotations

import pathlib
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase


class FixALegacySdkRemovalTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("fix_a_user", password="x")

    def test_no_google_generativeai_anywhere_in_backend(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        offenders: list[str] = []
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if any(part in {"venv", ".git", "__pycache__", "node_modules"} for part in path.parts):
                continue
            if path.suffix not in {".py", ".txt", ".toml", ".md"}:
                continue
            # Exclude this test file and the audit summary docs if any
            if path.name == "tests_niva_audit_fixes.py":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "google.generativeai" in text or "google-generativeai" in text or "_configure_gemini" in text:
                offenders.append(str(path.relative_to(root)))
        self.assertEqual(offenders, [], f"Legacy google.generativeai references remain: {offenders}")

    def test_chat_general_and_health_guidance_call_llm(self):
        from api.niva.services.orchestrator import process_message

        with (
            mock.patch("api.niva.services.llm.available", return_value=True),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
            mock.patch(
                "api.niva.services.llm.generate_text",
                return_value='{"reply": "Why did the programmer quit? Because he did not get arrays.", "suggestedTask": null}',
            ) as gen_mock,
        ):
            res = process_message("Tell me a joke", user=self.user)
        self.assertTrue(res["success"])
        self.assertIn("arrays", res["reply"])
        self.assertNotEqual(res.get("response_type"), "error")
        self.assertTrue(gen_mock.called)

        with (
            mock.patch("api.niva.services.llm.available", return_value=True),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
            mock.patch(
                "api.niva.services.llm.generate_text",
                return_value="Rest your eyes, drink water, and take a 10-minute walk.",
            ) as health_mock,
        ):
            hres = process_message("I feel tired today, any tips?", user=self.user)
        self.assertTrue(hres["success"])
        self.assertIn("drink water", hres["reply"])
        self.assertNotEqual(hres.get("response_type"), "error")
        self.assertTrue(health_mock.called)

    def test_llm_exception_returns_honest_error_not_canned_string(self):
        from api.niva.services.orchestrator import process_message

        with (
            mock.patch("api.niva.services.llm.available", return_value=True),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
            mock.patch("api.niva.services.llm.generate_text", side_effect=RuntimeError("503 unavailable")),
        ):
            res = process_message("Tell me a joke", user=self.user)
        self.assertEqual(res.get("response_type"), "error")
        self.assertEqual(res.get("intent"), "error")
        self.assertIn("language model", res["reply"].lower())
        self.assertNotIn("I can check your Dayflow tasks", res["reply"])

    def test_gemini_tool_plan_uses_google_genai_function_calls(self):
        from api.niva.services.function_router import _gemini_tool_plan
        from api.niva.services.tool_registry import gemini_tools_for_user

        tools = gemini_tools_for_user(self.user)
        self.assertTrue(tools)
        self.assertTrue(hasattr(tools[0], "function_declarations"))
        fake_plan = [{"name": "task_list", "args": {"status": "pending"}}]
        with (
            mock.patch("api.niva.services.llm.available", return_value=True),
            mock.patch(
                "api.niva.services.llm.generate_function_calls",
                return_value=(fake_plan, None),
            ) as fc_mock,
        ):
            res = _gemini_tool_plan("What tasks do I have?", user=self.user, history=[])
        self.assertNotIn("error", res)
        plan = res.get("tool_plan") or []
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["name"], "task_list")
        self.assertTrue(fc_mock.called)


class FixBLLMResilienceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("fix_b_user", password="x")

    def test_retry_once_succeeds_and_honors_retry_after(self):
        from api.niva.services import llm

        calls: list[str] = []

        class _Resp:
            text = "recovered answer"

        def _fake_generate(*, model, contents, config):
            calls.append(model)
            if len(calls) == 1:
                raise RuntimeError("503 UNAVAILABLE Retry-After: 0.2")
            return _Resp()

        fake_client = mock.MagicMock()
        fake_client.models.generate_content.side_effect = _fake_generate
        before = llm.snapshot_stats()
        with (
            mock.patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}),
            mock.patch("api.niva.services.llm._blocked_until", 0.0),
            mock.patch("google.genai.Client", return_value=fake_client),
            mock.patch("api.niva.services.llm.time.sleep") as sleep_mock,
        ):
            out = llm.generate_text("hello", raise_on_error=True)
        after = llm.snapshot_stats()
        self.assertEqual(out, "recovered answer")
        self.assertEqual(len(calls), 2)
        self.assertEqual(after["retries"] - before["retries"], 1)
        self.assertEqual(after["fallbacks"] - before["fallbacks"], 0)
        sleep_mock.assert_called_once()
        self.assertAlmostEqual(sleep_mock.call_args[0][0], 0.2, places=2)

    def test_fallback_model_used_when_retry_fails(self):
        from api.niva.services import llm

        calls: list[str] = []

        class _Resp:
            text = "lite fallback reply"

        def _fake_generate(*, model, contents, config):
            calls.append(model)
            if len(calls) <= 2:
                raise RuntimeError("429 RESOURCE_EXHAUSTED")
            return _Resp()

        fake_client = mock.MagicMock()
        fake_client.models.generate_content.side_effect = _fake_generate
        before = llm.snapshot_stats()
        with (
            mock.patch.dict(
                "os.environ",
                {"GEMINI_API_KEY": "test-key", "NIVA_FALLBACK_MODEL": "gemini-2.5-flash-lite"},
            ),
            mock.patch("api.niva.services.llm._blocked_until", 0.0),
            mock.patch("google.genai.Client", return_value=fake_client),
            mock.patch("api.niva.services.llm.time.sleep"),
        ):
            out = llm.generate_text("hello", raise_on_error=True)
        after = llm.snapshot_stats()
        self.assertEqual(out, "lite fallback reply")
        self.assertEqual(calls[-1], "gemini-2.5-flash-lite")
        self.assertEqual(after["retries"] - before["retries"], 1)
        self.assertEqual(after["fallbacks"] - before["fallbacks"], 1)

    def test_both_primary_and_fallback_fail_raises_clean_exception(self):
        from api.niva.services import llm

        fake_client = mock.MagicMock()
        fake_client.models.generate_content.side_effect = TimeoutError("timed out")
        with (
            mock.patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}),
            mock.patch("api.niva.services.llm._blocked_until", 0.0),
            mock.patch("google.genai.Client", return_value=fake_client),
            mock.patch("api.niva.services.llm.time.sleep"),
        ):
            with self.assertRaises(llm.LLMUnavailableError):
                llm.generate_text("hello", raise_on_error=True)

    def test_router_model_env_override_and_trace_metadata_counts(self):
        from api.niva.services import llm
        from api.niva.services.orchestrator import process_message

        with mock.patch.dict("os.environ", {"NIVA_ROUTER_MODEL": "gemini-2.5-flash-lite"}):
            self.assertEqual(llm.router_model(), "gemini-2.5-flash-lite")

        def _flaky_text(*_a, **_kw):
            llm.STATS["retries"] += 1
            llm.STATS["fallbacks"] += 1
            return "recovered joke"

        with (
            mock.patch("api.niva.services.llm.available", return_value=True),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
            mock.patch("api.niva.services.llm.generate_text", side_effect=_flaky_text),
        ):
            res = process_message("Tell me a joke", user=self.user)
        meta = res.get("metadata") or {}
        self.assertEqual(meta.get("llm.retry"), 1)
        self.assertEqual(meta.get("llm.fallback"), 1)


class FixCWriteAuditLogTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("fix_c_user", password="x")

    def test_fast_path_task_create_audited_and_undone(self):
        from api.models import NivaAuditLog, Task
        from api.niva.services.orchestrator import process_message

        with (
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
        ):
            t1 = process_message("Add buy milk to my list", user=self.user)
            t2 = process_message("No deadline", user=self.user, history=[
                {"role": "user", "content": "Add buy milk to my list"},
                {"role": "assistant", "content": t1["reply"]},
            ])
            self.assertTrue(t2.get("tasksCreated"))
            self.assertEqual(Task.objects.filter(user=self.user).count(), 1)

            listed = process_message("What did you do today?", user=self.user)
            self.assertIn("task_create", listed["reply"])

            undone = process_message("Undo that", user=self.user)
            self.assertEqual(undone.get("intent"), "audit.undo")
            self.assertIn("Undid", undone["reply"])
            self.assertEqual(Task.objects.filter(user=self.user).count(), 0)
            row = NivaAuditLog.objects.filter(user=self.user, tool="task_create").first()
            self.assertIsNotNone(row)
            self.assertTrue(row.undone)

    def test_agent_run_write_logged_once_and_reads_not_logged(self):
        from api.models import ExternalEvent, NivaAuditLog, NivaAgentRun
        from api.niva.services.agent.runner import _execute_one
        from api.niva.services.autonomy.levels import set_autonomy_map
        from api.niva.services.tools import TOOL_HANDLERS
        from api.niva.services.workflow import run_tool

        run_obj = NivaAgentRun.objects.create(user=self.user, goal="Plan study", status="running")
        # Read tool should not create an audit entry
        r_read = run_tool(
            "task_list",
            handler=TOOL_HANDLERS["task_list"],
            user=self.user,
            message="What are my tasks?",
            intent={"primary_intent": "task.list"},
        )
        self.assertTrue(r_read.get("ok"))
        self.assertEqual(NivaAuditLog.objects.filter(user=self.user).count(), 0)

        # Agent-loop write should be audited exactly once
        set_autonomy_map(self.user, {"calendar": 2})
        r_write = _execute_one(
            self.user,
            "calendar_create",
            {"title": "Physics revision", "duration": 60},
            message="Schedule physics revision",
            route={"primary_intent": "day.plan", "entities": {}, "confirmed": True},
            saw_untrusted=False,
            run_obj=run_obj,
        )
        self.assertTrue(r_write.get("ok"))
        self.assertEqual(ExternalEvent.objects.filter(user=self.user).count(), 1)
        logs = NivaAuditLog.objects.filter(user=self.user, tool="calendar_create")
        self.assertEqual(logs.count(), 1)
        self.assertEqual(logs.first().run_id, run_obj.id)
