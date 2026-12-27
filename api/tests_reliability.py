"""Regressions for evidence-based replies and unambiguous workspace changes."""

from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, SimpleTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import Task


class ResponseEvidenceTests(SimpleTestCase):
    def test_mixed_results_include_failure(self):
        from api.niva.services.response_composer import compose

        result = compose(intent={"primary_intent": "task.create"}, context={}, tool_results=[
            {"ok": True, "user_message": "Added Buy milk.", "response_type": "task_confirmation"},
            {"ok": False, "tool": "memory_save", "user_message": "Memory could not be saved."},
        ])
        self.assertIn("Added Buy milk", result["reply"])
        self.assertIn("Memory could not be saved", result["reply"])
        self.assertTrue(result["metadata"]["partial_failure"])

    def test_empty_tool_result_cannot_fall_back_to_success_draft(self):
        from api.niva.services.response_composer import compose

        result = compose(intent={"primary_intent": "task.create"}, context={},
                         tool_results=[{"ok": False}], draft_reply="Done, saved everything.")
        self.assertEqual(result["response_type"], "error")
        self.assertNotIn("saved everything", result["reply"])

    def test_confirmation_is_preserved(self):
        from api.niva.services.response_composer import compose

        result = compose(intent={}, context={}, tool_results=[{
            "ok": False, "user_message": "Confirm deletion?", "response_type": "permission_confirmation",
        }])
        self.assertEqual(result["response_type"], "permission_confirmation")

    def test_tool_facts_are_not_rewritten_by_another_model(self):
        from api.niva.services.language import localize_reply

        original = "Paid 250. Reference INV-123. Could not save the second payment."
        with mock.patch("api.niva.services.language._gemini_localize", return_value="Paid 500. All done.") as model:
            result = localize_reply(original, reply_language="ml", preserve_facts=True)
        self.assertEqual(result, original)
        model.assert_not_called()

    def test_explicitly_unverified_result_is_not_success(self):
        from api.niva.services.workflow import verify_result

        result = verify_result("task_create", {"ok": True, "verified": False, "user_message": "Saved."})
        self.assertFalse(result["ok"])

    def test_truthy_string_is_not_verified_success(self):
        from api.niva.services.workflow import verify_result

        self.assertFalse(verify_result("task_create", {"ok": "false", "user_message": "Saved."})["ok"])

    def test_missing_sdk_falls_back_without_crashing(self):
        from api.niva.services.function_router import _gemini_tool_plan

        with mock.patch("api.niva.services.function_router.gemini_tools_for_user", side_effect=ImportError):
            self.assertEqual(_gemini_tool_plan("my tasks")["error"], "sdk_unavailable")

    def test_unknown_profile_does_not_invent_personal_details(self):
        from api.assistant_service import get_profile

        with mock.patch.dict("os.environ", {"ASSISTANT_PROFILE_ROLE": "", "ASSISTANT_PROFILE_LOCATION": ""}):
            profile = get_profile()
        self.assertNotIn("Kerala", profile["location"])
        self.assertNotIn("developer", profile["role"])

    def test_agent_ignores_invented_finish_draft_and_keeps_full_evidence(self):
        from api.niva.services.agent.runner import synthesize
        from api.niva.services.agent.scratchpad import Scratchpad

        pad = Scratchpad("check tasks")
        evidence = "Task A remains open. " + "Details. " * 60 + "Task Z remains open."
        pad.add(0, thought_summary="read", tool="task_list", args={},
                result={"ok": True, "user_message": evidence})
        result = synthesize(None, pad, reason="done", route={}, draft="All tasks completed.")
        self.assertNotIn("All tasks completed", result["reply"])
        self.assertIn("Task Z remains open", result["reply"])

    def test_agent_with_no_evidence_does_not_claim_success(self):
        from api.niva.services.agent.runner import synthesize
        from api.niva.services.agent.scratchpad import Scratchpad

        result = synthesize(None, Scratchpad("create task"), reason="done", route={}, draft="Saved the task.")
        self.assertNotIn("Saved the task", result["reply"])

    def test_agent_exposes_verified_mutations(self):
        from api.niva.services.agent.runner import synthesize
        from api.niva.services.agent.scratchpad import Scratchpad

        pad = Scratchpad("add task")
        pad.add(0, thought_summary="save", tool="task_create", args={}, is_write=True,
                result={"ok": True, "user_message": "Added milk.", "tasksCreated": True,
                        "tasks": [{"_id": "1", "title": "Milk"}]})
        result = synthesize(None, pad, reason="done", route={})
        self.assertTrue(result["tasksCreated"])
        self.assertEqual(result["tasks"][0]["title"], "Milk")
        self.assertTrue(result["metadata"]["mutated"])


class TaskReliabilityTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("reliability", password="x")

    def complete(self, message, entities=None):
        from api.niva.services.tools.task_tools import task_complete

        return task_complete(user=self.user, message=message, intent={"entities": entities or {}})

    def test_tied_matches_require_clarification(self):
        Task.objects.create(user=self.user, title="Weekly report 2")
        Task.objects.create(user=self.user, title="Weekly report 3")
        result = self.complete("mark weekly report done")
        self.assertFalse(result["ok"])
        self.assertEqual(Task.objects.filter(status="DONE").count(), 0)

    def test_only_unrelated_task_is_not_completed(self):
        Task.objects.create(user=self.user, title="Pay rent")
        result = self.complete("mark dentist task done")
        self.assertFalse(result["ok"])
        self.assertEqual(Task.objects.filter(status="DONE").count(), 0)

    def test_numbered_title_does_not_match_prefix(self):
        Task.objects.create(user=self.user, title="Report 2")
        intended = Task.objects.create(user=self.user, title="Report 20")
        result = self.complete("mark report 20 done")
        self.assertTrue(result["ok"])
        self.assertEqual(Task.objects.get(status="DONE").pk, intended.pk)

    def test_duplicate_titles_are_ambiguous(self):
        Task.objects.create(user=self.user, title="Buy milk")
        Task.objects.create(user=self.user, title="Buy milk")
        self.assertFalse(self.complete("mark buy milk done")["ok"])

    def test_router_title_hint_is_used(self):
        intended = Task.objects.create(user=self.user, title="Pay rent")
        Task.objects.create(user=self.user, title="Call dentist")
        result = self.complete("mark it done", {"title_hint": "Call dentist"})
        self.assertTrue(result["ok"])
        intended.refresh_from_db()
        self.assertEqual(intended.status, "TODO")

    def test_today_filter_matches_local_day_and_includes_undated(self):
        client = APIClient()
        client.force_login(self.user)
        local_now = timezone.make_aware(datetime(2026, 12, 28, 0, 30))
        undated = Task.objects.create(user=self.user, title="Undated")
        today = Task.objects.create(user=self.user, title="Today", due_date=local_now)
        Task.objects.create(user=self.user, title="Done", status="DONE", due_date=local_now)
        with mock.patch("api.views.timezone.localtime", return_value=local_now):
            result = client.get("/api/tasks?filter=today")
        self.assertEqual(result.status_code, 200)
        self.assertEqual({row["id"] for row in result.data["tasks"]}, {undated.pk, today.pk})

    def test_tool_exception_does_not_promise_rollback(self):
        from api.niva.services.workflow import run_tool

        def partial_write(**kwargs):
            Task.objects.create(user=self.user, title="Partial write")
            raise RuntimeError("failed after write")

        decision = SimpleNamespace(allowed=True, status="allow", needs_confirmation=False,
                                   effect="write", as_dict=lambda: {})
        with mock.patch("api.niva.services.workflow.check_tool_permission", return_value=decision):
            result = run_tool("task_create", handler=partial_write, user=self.user,
                              message="add task", intent={})
        self.assertFalse(result["ok"])
        self.assertTrue(Task.objects.filter(title="Partial write").exists())
        self.assertNotIn("Nothing was changed", result["user_message"])


class GroundingEvidenceTests(SimpleTestCase):
    def test_google_answer_without_grounding_sources_is_rejected(self):
        from api.niva.services.research import google_grounded

        response = SimpleNamespace(text="An invented current price is 999.", candidates=[])
        client = mock.Mock()
        client.models.generate_content.return_value = response
        with (
            mock.patch("api.assistant_service._env", return_value="test-key"),
            mock.patch("google.genai.Client", return_value=client),
            mock.patch.object(google_grounded, "_blocked_until", 0),
        ):
            self.assertIsNone(google_grounded.grounded_search("current price"))


class NoteDeletionPersistenceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("note_deletion", password="x")
        self.client = APIClient()
        self.client.force_login(self.user)

    def test_deleted_note_is_absent_from_notes_and_home_dashboard(self):
        from api.models import Note

        note = Note.objects.create(user=self.user, title="Remove from home", content="Private note")
        self.assertIn(str(note.pk), {row["_id"] for row in self.client.get("/api/notes").data["notes"]})
        response = self.client.delete(f"/api/notes?id={note.pk}")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertFalse(Note.objects.filter(pk=note.pk).exists())
        for endpoint in ("/api/notes", "/api/dashboard"):
            data = self.client.get(endpoint).data
            self.assertNotIn(str(note.pk), {row["_id"] for row in data["notes"]})

    def test_deleting_note_does_not_delete_another_users_note(self):
        from api.models import Note

        other = get_user_model().objects.create_user("other_note_owner", password="x")
        note = Note.objects.create(user=other, title="Keep private")
        self.client.delete(f"/api/notes?id={note.pk}")
        self.assertTrue(Note.objects.filter(pk=note.pk, user=other).exists())


class FinanceAndPlanningTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("finance_plan", password="x")

    def test_grouped_amount_is_not_truncated(self):
        from api.niva.services.finance import parse_add_transaction_draft

        draft = parse_add_transaction_draft("add expense 1,250.50 for rent")
        self.assertEqual(draft["amount"], 1250.50)

    def test_ambiguous_amount_requires_clarification(self):
        from api.niva.services.finance import parse_add_transaction_draft

        self.assertIsNone(parse_add_transaction_draft("add expense for 2 books costing 500"))

    def test_negative_and_nonfinite_amounts_are_rejected(self):
        from api.models import Transaction
        from api.niva.services.tools.finance_tools import add_transaction

        for amount in (-250, "NaN", "Infinity"):
            result = add_transaction(user=self.user, message="add expense", intent={
                "entities": {"transaction_draft": {"amount": amount, "title": "Rent"}},
            })
            self.assertFalse(result["ok"])
        self.assertEqual(Transaction.objects.count(), 0)

    def test_finance_api_rejects_invalid_amounts_and_repayments(self):
        from api.models import Debt, Transaction

        client = APIClient()
        client.force_login(self.user)
        for amount in (-10, "NaN", "Infinity", "invalid"):
            response = client.post("/api/finance", {"title": "Rent", "amount": amount, "type": "EXPENSE"}, format="json")
            self.assertEqual(response.status_code, 400)
        self.assertEqual(Transaction.objects.count(), 0)
        debt = Debt.objects.create(user=self.user, person_name="Friend", type="OWED_BY_ME", total_amount=100, paid_amount=20)
        for amount in (-1, 0, 81, "NaN", "invalid"):
            response = client.patch("/api/finance", {"debtId": debt.pk, "repaymentAmount": amount}, format="json")
            self.assertEqual(response.status_code, 400)
        debt.refresh_from_db()
        self.assertEqual(debt.paid_amount, 20)
        response = client.patch("/api/finance", {"debtId": debt.pk, "repaymentAmount": "0.10"}, format="json")
        self.assertEqual(response.status_code, 200)
        debt.refresh_from_db()
        from decimal import Decimal

        self.assertEqual(debt.paid_amount, Decimal("20.10"))

    def test_zero_minute_plan_does_not_schedule_four_hours(self):
        from api.niva.services.planning.planner import build_daily_plan

        Task.objects.create(user=self.user, title="Work")
        plan = build_daily_plan(self.user, available_minutes=0)
        self.assertEqual(plan["time_blocks"], [])
        self.assertIsNone(plan["learning_target"])

    def test_dashboard_balance_excludes_other_months_and_counts_debt_payments(self):
        from api.models import Transaction

        now = timezone.make_aware(datetime(2026, 12, 15, 10))
        for kind, amount, date in (("INCOME", 1000, now), ("EXPENSE", 100, now),
                                   ("DEBT_PAYMENT", 50, now),
                                   ("INCOME", 9999, timezone.make_aware(datetime(2027, 1, 2)))):
            Transaction.objects.create(user=self.user, title=kind, type=kind, amount=amount, date=date)
        client = APIClient()
        client.force_login(self.user)
        with mock.patch("api.views.timezone.localtime", return_value=now):
            result = client.get("/api/dashboard")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data["stats"]["netBalance"], 850)

    def test_breaks_and_learning_fit_inside_available_time(self):
        from api.models import LearningGoal
        from api.niva.services.planning.planner import build_daily_plan

        for i in range(3):
            Task.objects.create(user=self.user, title=f"Work {i}", priority="MEDIUM")
        LearningGoal.objects.create(user=self.user, title="Python")
        now = timezone.make_aware(datetime(2026, 12, 28, 10))
        with mock.patch("api.niva.services.planning.planner.timezone.localtime", return_value=now):
            plan = build_daily_plan(self.user, available_minutes=60)
        blocks = plan["time_blocks"]
        start = datetime.strptime(blocks[0]["start"], "%H:%M")
        end = datetime.strptime(blocks[-1]["end"], "%H:%M")
        learning = (plan["learning_target"] or {}).get("duration_minutes", 0)
        self.assertLessEqual((end - start).total_seconds() / 60 + learning, 60)

    def test_background_unavailable_does_not_claim_queued(self):
        from api.models import NivaResearchReport
        from api.niva.services.research.pipeline import run_research

        with (
            mock.patch("api.niva.flags.user_flag", return_value=True),
            mock.patch("api.niva.tasks.deep_research_task", None),
            mock.patch("api.niva.services.llm.available", return_value=False),
        ):
            result = run_research("Research test topic", user=self.user, depth="deep", adapters=[],
                                  fetch_pages=False, allow_background=True)
        self.assertFalse(result["data"].get("queued", False))
        self.assertFalse(NivaResearchReport.objects.filter(status="queued").exists())

    def test_background_completion_updates_original_report(self):
        from api.models import NivaResearchReport
        from api.niva.services.research.pipeline import run_research

        queued = NivaResearchReport.objects.create(user=self.user, query="Topic", status="queued")
        with mock.patch("api.niva.services.llm.available", return_value=False):
            result = run_research("Topic", user=self.user, adapters=[], fetch_pages=False, report_id=queued.pk)
        queued.refresh_from_db()
        self.assertEqual(result["data"]["report_id"], queued.pk)
        self.assertEqual(queued.status, "completed")
        self.assertEqual(NivaResearchReport.objects.count(), 1)


class PrivacyAndAvatarTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("avatar_user", password="x")
        self.other = get_user_model().objects.create_user("other_private_user", password="x")

    def test_owner_name_alone_does_not_grant_admin(self):
        from api.views import is_super_admin

        for name in ("arju", "arjun"):
            impostor, _ = get_user_model().objects.update_or_create(
                username=name, defaults={"is_superuser": False, "is_staff": False},
            )
            self.assertFalse(is_super_admin(impostor))
            client = APIClient()
            client.force_login(impostor)
            self.assertEqual(client.get("/api/admin/users").status_code, 403)

    def test_owner_environment_profile_is_not_assigned_to_other_users(self):
        from api.assistant_service import get_profile

        with mock.patch.dict("os.environ", {"ASSISTANT_PROFILE_ROLE": "Owner's private role", "ASSISTANT_PROFILE_LOCATION": "Owner's private city"}):
            profile = get_profile(self.user)
        self.assertEqual(profile["role"], "Not provided")
        self.assertEqual(profile["location"], "Not provided")

    def test_auth_check_does_not_create_privileged_accounts(self):
        client = APIClient()
        self.assertEqual(client.get("/api/auth/me").status_code, 401)
        self.assertFalse(get_user_model().objects.filter(is_superuser=True).exists())

    def test_avatar_request_returns_real_image_without_model(self):
        from pathlib import Path
        from django.conf import settings
        from api.niva.services.orchestrator import process_message

        with mock.patch("api.niva.services.function_router.resolve_route", side_effect=AssertionError("No model needed")):
            result = process_message("show me the photo of your niva avathar", user=self.user)
        self.assertEqual(result["response_type"], "image")
        self.assertTrue(result["attachments"])
        self.assertNotIn("/api/", result["reply"])
        path = Path(settings.BASE_DIR).parent / "frontend" / "public" / result["attachments"][0]["url"].lstrip("/")
        self.assertTrue(path.is_file())

    def test_unrelated_photo_does_not_return_niva(self):
        from api.niva.services.presentation import avatar_reply

        self.assertIsNone(avatar_reply("show a photo of a cat"))
        self.assertIsNone(avatar_reply("can you show me a photo of a cat"))
        self.assertIsNone(avatar_reply("Niva, show me a photo of a cat"))

    def test_both_chat_endpoints_return_avatar_attachment(self):
        client = APIClient()
        client.force_login(self.user)
        for endpoint in ("/api/assistant/chat", "/api/niva/chat"):
            result = client.post(endpoint, {"message": "show me your avatar"}, format="json")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.data["response_type"], "image")
            self.assertEqual(result.data["attachments"][0]["url"], "/images/assistant/smrti-default.webp")

    def test_public_reply_filters_internal_urls_and_secrets(self):
        from api.niva.services.presentation import protect_public_response

        result = protect_public_response({
            "reply": "Call /api/auth/me or http://127.0.0.1:8000/api/niva/chat or https://dayflow.example/api/tasks. GEMINI_API_KEY=test-secret",
            "data": {"api_key": "test-secret"},
            "sources": [{"url": "https://example.com/article"}],
        })
        self.assertNotIn("/api/", str(result))
        self.assertNotIn("test-secret", str(result))
        self.assertEqual(result["sources"][0]["url"], "https://example.com/article")

    def test_project_help_does_not_expose_database_or_mixed_api_requests(self):
        from api.niva.services.tools.project_tools import project_search

        for message in ("where do i add savings goals", "which table stores bills", "which table and api route stores bills"):
            result = project_search(user=self.user, message=message)
            self.assertNotIn("api_bill", str(result))
            self.assertNotIn("api_usersettings", str(result))
            self.assertNotIn("/api/", str(result))

    def test_other_users_tasks_and_conversations_are_not_recalled(self):
        from api.niva.services.conversation_manager import get_or_create_conversation

        Task.objects.create(user=self.other, title="Other user's private task")
        client = APIClient()
        client.force_login(self.user)
        result = client.get("/api/tasks")
        self.assertNotIn("Other user's private task", str(result.data))
        other_conversation = get_or_create_conversation(self.other)
        own = get_or_create_conversation(self.user, other_conversation.pk)
        self.assertEqual(own.user_id, self.user.pk)
        self.assertNotEqual(own.pk, other_conversation.pk)

    def test_vector_candidates_are_rescoped_to_current_user(self):
        from api.models import AssistantChunk
        from api.niva.services.rag.retrieve import hybrid_retrieve

        foreign = AssistantChunk.objects.create(user=self.other, source_type="KNOWLEDGE", source_id="private", title="Secret", content="Secret")
        with (
            mock.patch("api.niva.flags.user_flag", return_value=True),
            mock.patch("api.assistant_service.embed_query", return_value=[1.0]),
            mock.patch("api.niva.services.queue.get_cached_embedding", return_value=[1.0]),
            mock.patch("api.niva.services.rag.pgvector_backend.vector_candidates", return_value=[(foreign.pk, 1.0)]),
            mock.patch("api.niva.services.rag.pgvector_backend.fts_candidates", return_value=[]),
        ):
            self.assertEqual(hybrid_retrieve("Secret", user=self.user), [])
