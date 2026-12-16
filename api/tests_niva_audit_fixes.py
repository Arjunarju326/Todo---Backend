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
