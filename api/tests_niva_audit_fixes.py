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
            mock.patch.dict("os.environ", {"NIVA_AGENT_LOOP": "1"}),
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


class FixDPlanningComplexityGateTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("fix_d_user", password="x")

    def test_26_labeled_complexity_examples(self):
        from api.niva.services.agent.planner import is_complex

        day_route = {"primary_intent": "day.plan", "confidence": 0.94, "tools_required": ["task_list"]}
        task_route = {"primary_intent": "task.list", "confidence": 0.95, "tools_required": ["task_list"]}
        chat_route = {"primary_intent": "chat.general", "confidence": 0.5, "tools_required": []}

        labeled = [
            # Complex (True)
            (day_route, "Plan my week. I have the physics exam on Friday and I'm low on money.", True),
            (day_route, "Plan my week", True),
            (day_route, "Plan my month around travel", True),
            (chat_route, "Schedule my next 5 days", True),
            (day_route, "Organize my week for finals", True),
            (day_route, "Plan this week for me", True),
            (day_route, "Plan my day, I have an exam Friday and very tight budget", True),
            (day_route, "Plan my day around a headache and a 3pm meeting", True),
            (day_route, "Plan my day, only have 45 min and an assignment deadline", True),
            (task_route, "Show my tasks and then email my manager", True),
            (task_route, "Check my tasks and also schedule a review block", True),
            (day_route, "Plan my day and also add buy milk", True),
            (chat_route, "Compare my options and figure out the best way", True),
            # Simple / fast path (False)
            (day_route, "Plan my day, 90 min", False),
            (day_route, "Plan my day", False),
            (day_route, "Plan my day for today", False),
            (day_route, "What should I focus on now?", False),
            (day_route, "I only have 30 minutes", False),
            (day_route, "Schedule my day", False),
            (task_route, "What are my pending tasks right now?", False),
            (task_route, "Show my tasks", False),
            ({"primary_intent": "task.create", "confidence": 0.94, "tools_required": ["task_create"]}, "Add buy milk to my list", False),
            ({"primary_intent": "finance.summary", "confidence": 0.95, "tools_required": ["spending_summary"]}, "How much did I spend this month?", False),
            ({"primary_intent": "habit.progress", "confidence": 0.95, "tools_required": ["habit_get_today"]}, "How are my habits today?", False),
            ({"primary_intent": "memory.recall", "confidence": 0.95, "tools_required": ["memory_search"]}, "Where do I work?", False),
            ({"primary_intent": "habit.progress", "confidence": 0.95, "tools_required": ["habit_get_today", "goal_get_active"]}, "How are my habits and goals looking?", False),
        ]
        self.assertGreaterEqual(len(labeled), 25)
        for route, msg, expected in labeled:
            self.assertEqual(
                is_complex(route, msg),
                expected,
                f"Failed complexity gate for {msg!r} (expected {expected})",
            )

    def test_orchestrator_routes_complex_week_plan_to_agent_and_simple_day_to_fast_path(self):
        from api.models import Task
        from api.niva.services.orchestrator import process_message

        Task.objects.create(user=self.user, title="Revise Physics chapters")

        with (
            mock.patch.dict("os.environ", {"NIVA_AGENT_LOOP": "1"}),
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
        ):
            week_res = process_message(
                "Plan my week. I have the physics exam on Friday and I'm low on money.",
                user=self.user,
            )
            day_res = process_message("Plan my day, 90 min", user=self.user)

        self.assertTrue((week_res.get("metadata") or {}).get("used_agent_loop"))
        self.assertEqual((week_res.get("metadata") or {}).get("gate_decision"), "agent_loop")
        self.assertFalse((day_res.get("metadata") or {}).get("used_agent_loop"))
        self.assertEqual((day_res.get("metadata") or {}).get("gate_decision"), "fast_path")


class FixEAdvisorScoringTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("fix_e_user", password="x")

    def test_normalization_scales_10_100_and_unit(self):
        from api.niva.services.advisor.options import DECISION_TEMPLATES
        from api.niva.services.advisor.profile_fit import fit_score

        criteria = DECISION_TEMPLATES["purchase"]
        s10_good = fit_score({"total cost": 9, "reliability & quality": 8, "timing & urgency": 7, "reversibility / resale": 9}, criteria)
        s10_bad = fit_score({"total cost": 3, "reliability & quality": 8, "timing & urgency": 9, "reversibility / resale": 4}, criteria)
        self.assertLess(s10_good, 1.0)
        self.assertNotEqual(s10_good, s10_bad)

        s100_good = fit_score({"total cost": 90, "reliability & quality": 80, "timing & urgency": 70, "reversibility / resale": 90}, criteria)
        self.assertAlmostEqual(s100_good, s10_good, places=4)

        s01 = fit_score({"total cost": 0.9, "reliability & quality": 0.8, "timing & urgency": 0.7, "reversibility / resale": 0.9}, criteria)
        self.assertAlmostEqual(s01, s10_good, places=4)

    def test_run_advisor_scales_1_to_10_llm_scores_and_breaks_ties(self):
        from api.niva.services.advisor.options import run_advisor

        fake_1_10 = {
            "options": [
                {
                    "id": "buy_now",
                    "title": "Buy new immediately",
                    "summary": "Fastest",
                    "pros": ["Now"],
                    "cons": ["Expensive"],
                    "cost": {"upfront": 80000, "currency": "INR"},
                    "reversibility": "hard",
                    "risks": ["Price drop", "Overbudget"],
                    "criterion_scores": {"total cost": 3, "reliability & quality": 8, "timing & urgency": 9, "reversibility / resale": 4},
                },
                {
                    "id": "wait_sale",
                    "title": "Wait for festive sale",
                    "summary": "Saves money",
                    "pros": ["Discount"],
                    "cons": ["Wait"],
                    "cost": {"upfront": 0, "currency": "INR"},
                    "reversibility": "easy",
                    "risks": ["Wait 2 weeks"],
                    "criterion_scores": {"total cost": 9, "reliability & quality": 8, "timing & urgency": 7, "reversibility / resale": 9},
                },
                {
                    "id": "refurb_now",
                    "title": "Buy refurbished",
                    "summary": "Middle path",
                    "pros": ["Budget"],
                    "cons": ["Warranty"],
                    "cost": {"upfront": 40000, "currency": "INR"},
                    "reversibility": "moderate",
                    "risks": ["Battery wear"],
                    "criterion_scores": {"total cost": 8, "reliability & quality": 6, "timing & urgency": 8, "reversibility / resale": 7},
                },
            ]
        }
        with (
            mock.patch("api.niva.services.llm.available", return_value=True),
            mock.patch("api.niva.services.llm.generate_json", return_value=fake_1_10),
        ):
            res = run_advisor("Should I buy a laptop now or wait for the sale?", user=self.user)
        opts = res["data"]["options"]
        scores = [o["fit_score"] for o in opts]
        self.assertGreater(len(set(scores)), 1)
        self.assertLess(max(scores), 1.0)
        self.assertEqual(res["data"]["recommended"], "wait_sale")
        self.assertIn("stable_winner", res["data"])

    def test_near_tie_tie_breaker_prefers_lower_cost_then_reversibility_then_fewer_risks(self):
        from api.niva.services.advisor.profile_fit import sort_options_deterministic

        tied = [
            {"id": "high_cost", "fit_score": 0.805, "cost": {"upfront": 5000}, "reversibility": "easy", "risks": []},
            {"id": "hard_rev", "fit_score": 0.809, "cost": {"upfront": 0}, "reversibility": "hard", "risks": []},
            {"id": "risky", "fit_score": 0.808, "cost": {"upfront": 0}, "reversibility": "easy", "risks": ["a", "b"]},
            {"id": "winner", "fit_score": 0.800, "cost": {"upfront": 0}, "reversibility": "easy", "risks": ["a"]},
        ]
        ordered = sort_options_deterministic(tied, tie_epsilon=0.01)
        self.assertEqual([o["id"] for o in ordered], ["winner", "risky", "hard_rev", "high_cost"])


class FixFMemoryHygieneTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("fix_f_user", password="x")

    def test_exact_audit_save_split_forget_and_recall_sequence(self):
        from api.models import AssistantMemory
        from api.niva.services.orchestrator import process_message

        # Unrelated high-importance goal that used to hijack "Where do I live now?"
        AssistantMemory.objects.create(
            user=self.user,
            title="Savings Goal",
            content="Saving 60000 for a new laptop",
            category="goal",
            importance=9,
            explicit=True,
        )

        with (
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
        ):
            r_save = process_message(
                "I work at Zoho as a backend engineer and I live in Kochi",
                user=self.user,
            )
            self.assertEqual(r_save.get("intent"), "memory.save")
            active_keys = set(
                AssistantMemory.objects.filter(user=self.user, is_active=True, status="active")
                .values_list("key", flat=True)
            )
            self.assertIn("works_at", active_keys)
            self.assertIn("lives_in", active_keys)

            r_forget = process_message("Forget that I live in Kochi", user=self.user)
            self.assertEqual(r_forget.get("intent"), "memory.forget")
            self.assertFalse(
                AssistantMemory.objects.filter(user=self.user, key="lives_in", is_active=True).exists()
            )
            self.assertTrue(
                AssistantMemory.objects.filter(user=self.user, key="works_at", is_active=True).exists()
            )

            r_work = process_message("Where do I work?", user=self.user)
            self.assertIn("Zoho", r_work["reply"])
            self.assertNotIn("Kochi", r_work["reply"])

            r_live = process_message("Where do I live now?", user=self.user)
            self.assertIn("saved", r_live["reply"].lower())
            self.assertNotIn("laptop", r_live["reply"].lower())
            self.assertNotIn("60000", r_live["reply"])

    def test_two_part_recall_answers_both_and_reports_missing_part(self):
        from api.niva.services.memory.updater import upsert_canonical_memory
        from api.niva.services.orchestrator import process_message

        upsert_canonical_memory(
            user=self.user,
            title="Workplace",
            content="Works at Zoho as a backend engineer",
            key="works_at",
            category="profile",
            importance=8,
        )
        upsert_canonical_memory(
            user=self.user,
            title="Amma birthday",
            content="Amma's birthday is March 4",
            key="amma_birthday",
            category="episodic",
            importance=8,
        )

        with (
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
        ):
            r_both = process_message("Where do I work and when is Amma's birthday?", user=self.user)
            self.assertIn("Zoho", r_both["reply"])
            self.assertIn("March 4", r_both["reply"])

            r_partial = process_message("Where do I work and what is my favorite color?", user=self.user)
            self.assertIn("Zoho", r_partial["reply"])
            self.assertIn("don't have that saved", r_partial["reply"].lower())

    def test_ambiguous_forget_asks_without_archiving(self):
        from api.models import AssistantMemory
        from api.niva.services.orchestrator import process_message

        AssistantMemory.objects.create(user=self.user, title="Bank PIN note", content="SBI savings account branch Thrissur", explicit=True)
        AssistantMemory.objects.create(user=self.user, title="Bank card note", content="SBI credit card billing 15th", explicit=True)

        with (
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
        ):
            res = process_message("Forget my SBI note", user=self.user)
        self.assertEqual(res.get("response_type"), "clarification")
        self.assertEqual(AssistantMemory.objects.filter(user=self.user, is_active=True).count(), 2)


class FixGDeepResearchQualityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("fix_g_user", password="x")

    def test_academic_adapter_skipped_for_india_sip_query(self):
        from api.niva.services.research.pipeline import run_research
        from api.niva.services.research.sources import SourceHit, should_use_academic_adapter

        self.assertFalse(
            should_use_academic_adapter(
                "Research the best way to start investing 5000 rupees a month in India.",
                allow_llm_check=False,
            )
        )
        self.assertTrue(
            should_use_academic_adapter(
                "Research sparse attention transformer neural network benchmarks",
                allow_llm_check=False,
            )
        )

        academic = mock.MagicMock()
        academic.name = "arxiv"
        tavily = mock.MagicMock()
        tavily.name = "tavily"
        tavily.search.return_value = [
            SourceHit(
                title="Starting a 5000 INR Monthly SIP in India",
                url="https://rbi.org.in/sip-india",
                snippet="Start a monthly 5000 rupee SIP in a Nifty 50 index fund via SEBI registered platform.",
                domain="rbi.org.in",
                provider="tavily",
            ),
            SourceHit(
                title="Unrelated Cooking Recipe Blog",
                url="https://example.com/pasta",
                snippet="Boil pasta with tomato sauce and basil leaves.",
                domain="example.com",
                provider="tavily",
            ),
        ]

        with (
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch("api.niva.services.research.pipeline.fetch_page", return_value=None),
        ):
            res = run_research(
                "Research the best way to start investing 5000 rupees a month in India.",
                user=self.user,
                adapters=(tavily, academic),
            )
        academic.search.assert_not_called()
        urls = [s["url"] for s in res["sources"]]
        self.assertIn("https://rbi.org.in/sip-india", urls)
        self.assertNotIn("https://example.com/pasta", urls)
        self.assertIn("information only", res["user_message"].lower())

    def test_parallel_fetch_speed_and_honest_empty_verification(self):
        import time
        from api.niva.services.research.pipeline import run_research
        from api.niva.services.research.sources import FetchedPage, SourceHit

        adapter = mock.MagicMock()
        adapter.name = "tavily"
        adapter.search.return_value = [
            SourceHit(
                title=f"India SIP Mutual Fund Guide {i}",
                url=f"https://amfiindia.com/guide-{i}",
                snippet="Monthly SIP investing in India mutual funds offers rupee cost averaging.",
                domain="amfiindia.com",
                provider="tavily",
            )
            for i in range(6)
        ]

        def _slow_fetch(url, **_kw):
            time.sleep(0.15)
            return FetchedPage(
                url=url,
                title="SIP Guide",
                text="Short.",  # Too short (<6 words) so verification drops everything
                retrieved_at="2026-12-16T00:00:00Z",
                content_hash="abc",
            )

        t0 = time.monotonic()
        with (
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch("api.niva.services.research.pipeline.fetch_page", side_effect=_slow_fetch),
            mock.patch("api.niva.services.research.pipeline._extract_claims_from_page", return_value=[{"claim": "Fake claim", "support_quote": "nonexistent quote", "page_url": "https://amfiindia.com/guide-0"}]),
        ):
            res = run_research(
                "Research mutual fund SIP in India",
                user=self.user,
                depth="standard",
                adapters=(adapter,),
            )
        elapsed = time.monotonic() - t0
        # 6 * 0.15s = 0.9s sequentially; parallel pool should be well under 0.65s
        self.assertLess(elapsed, 0.75)
        self.assertIn("could not verify", res["user_message"].lower())
        self.assertEqual(res["data"]["findings"], [])


class FixHLanguageEmailMultiToolOpenLoopTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("fix_h_user", password="x")

    def test_22_english_sentences_stay_en_and_manglish_ml_detected(self):
        from api.niva.services.language import detect_language

        english_sentences = [
            "What are my pending tasks right now?",
            "Show me my tasks for today.",
            "Undo that",
            "Undo the last action",
            "Add buy milk to my task list",
            "Create a task to call the bank tomorrow",
            "How much did I spend this month?",
            "Should I buy a laptop now or wait for the sale?",
            "Plan my day, 90 min",
            "Tell me a joke",
            "I feel tired today, any tips?",
            "Summarize what we talked about",
            "Email my professor that I'll miss class.",
            "How are my habits and goals looking?",
            "Where do I work and when is Amma's birthday?",
            "Forget that I live in Kochi",
            "What did you do today?",
            "Mark my task complete",
            "Give me a quiz on Python",
            "Explain how caching works",
            "What are the top expenses this week?",
            "Research the best mutual funds in India.",
        ]
        self.assertGreaterEqual(len(english_sentences), 20)
        for sent in english_sentences:
            self.assertEqual(detect_language(sent), "en", f"Misclassified as non-en: {sent!r}")

        self.assertEqual(detect_language("innale njan enthokke cheythu?"), "manglish")
        self.assertEqual(detect_language("ee maasam ethra chilavayi?"), "manglish")
        self.assertEqual(detect_language("ഇന്ന് എനിക്ക് എന്തൊക്കെ ടാസ്കുകൾ ഉണ്ട്?"), "ml")

    def test_manglish_and_malayalam_routing_both_llm_and_fallback(self):
        from api.niva.services.function_router import resolve_route

        r_act = resolve_route("innale njan enthokke cheythu?", user=self.user)
        self.assertEqual(r_act["primary_intent"], "activity.recall")
        self.assertEqual(r_act["entities"].get("period"), "yesterday")

        r_fin = resolve_route("ee maasam ethra chilavayi?", user=self.user)
        self.assertEqual(r_fin["primary_intent"], "finance.summary")

        with mock.patch("api.niva.services.llm.available", return_value=False):
            r_ml_offline = resolve_route("ഇന്ന് എനിക്ക് എന്തൊക്കെ ടാസ്കുകൾ ഉണ്ട്?", user=self.user)
        self.assertEqual(r_ml_offline["primary_intent"], "task.list")
        self.assertIn("task_list", r_ml_offline["tools_required"])

        with (
            mock.patch("api.niva.services.llm.available", return_value=True),
            mock.patch("api.niva.services.llm.generate_text", return_value="what tasks do I have today?"),
        ):
            r_ml_llm = resolve_route("ഇന്ന് എനിക്ക് എന്തൊക്കെ ടാസ്കുകൾ ഉണ്ട്?", user=self.user)
        self.assertEqual(r_ml_llm["primary_intent"], "task.list")

    def test_email_draft_creates_draft_only_with_subject_and_body(self):
        from api.niva.services.orchestrator import process_message

        with (
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
        ):
            res = process_message("Email my professor that I'll miss class.", user=self.user)
        self.assertEqual(res.get("intent"), "email.draft")
        self.assertEqual(res.get("response_type"), "draft_confirmation")
        self.assertIn("Subject:", res["reply"])
        self.assertTrue((res.get("data") or {}).get("draft_only"))
        self.assertIn("confirm", res["reply"].lower())

    def test_habits_and_goals_runs_both_tools_and_composes_one_answer(self):
        from api.models import Habit, LearningGoal
        from api.niva.services.orchestrator import process_message

        Habit.objects.create(user=self.user, name="Morning Walk")
        LearningGoal.objects.create(user=self.user, title="Django Mastery", category="TECH")

        with (
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
        ):
            res = process_message("How are my habits and goals looking?", user=self.user)
        meta = res.get("metadata") or {}
        tool_names = [c.get("name") for c in (meta.get("tool_call_log") or [])]
        self.assertIn("habit_get_today", tool_names)
        self.assertIn("goal_get_active", tool_names)
        self.assertIn("Morning Walk", res["reply"])
        self.assertIn("Django Mastery", res["reply"])

    def test_task_intake_continuation_does_not_create_open_loops(self):
        from api.models import NivaOpenLoop
        from api.niva.services.orchestrator import process_message

        with (
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch("api.niva.services.function_router.function_calling_enabled", return_value=False),
        ):
            t1 = process_message("I need to add a domain for my portfolio site", user=self.user)
            t2 = process_message(
                "Dayflow portfolio, by Friday 6pm",
                user=self.user,
                history=[
                    {"role": "user", "content": "I need to add a domain for my portfolio site"},
                    {"role": "assistant", "content": t1["reply"]},
                ],
            )
        self.assertTrue(t2.get("tasksCreated"))
        loops = list(NivaOpenLoop.objects.filter(user=self.user).values_list("text", flat=True))
        self.assertNotIn("Dayflow portfolio, by Friday 6pm", loops)
        self.assertNotIn("No deadline", loops)
