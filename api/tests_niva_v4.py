"""Niva v4 behaviour tests (run offline — the LLM is patched off)."""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from api.models import (
    NivaFeedback,
    NivaInsight,
    NivaKnowledge,
    NivaPendingAction,
    Task,
    TaskStatus,
    Transaction,
)

User = get_user_model()


class _OfflineMixin:
    """No Gemini and no Gemini router — pure keyword routing, deterministic."""

    def _start_offline(self):
        self._patches = [
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch(
                "api.niva.services.function_router.function_calling_enabled",
                return_value=False,
            ),
            mock.patch("api.assistant_service._configure_gemini", return_value=None),
        ]
        for p in self._patches:
            p.start()

    def _stop_offline(self):
        for p in self._patches:
            p.stop()


class TaskIntakeTests(_OfflineMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("intake_user", password="x")
        self._start_offline()

    def tearDown(self):
        self._stop_offline()

    def _chat(self, msg, history=None):
        from api.niva.services.orchestrator import process_message

        return process_message(msg, user=self.user, history=history or [])

    def test_screenshot_message_asks_instead_of_saving(self):
        r = self._chat(
            "i need to add a new domain name for this project and needd to start a new project also"
        )
        self.assertTrue(r["success"])
        self.assertEqual(Task.objects.filter(user=self.user).count(), 0)
        self.assertFalse(r["tasksCreated"])
        reply = r["reply"].lower()
        self.assertIn("project", reply)
        self.assertIn("timeline", reply)
        # titles are clean — no "i need to" / "needd" garbage
        self.assertIn("add a new domain name for this project", reply)
        self.assertIn("start a new project", reply)
        self.assertNotIn("needd", reply)
        self.assertEqual(
            NivaPendingAction.objects.filter(user=self.user, kind="task_intake").count(), 1
        )

    def test_answer_saves_tasks_with_project_and_deadline(self):
        self._chat("i need to add a new domain name for this project and needd to start a new project also")
        r = self._chat("Dayflow, by friday")
        self.assertTrue(r["tasksCreated"], r["reply"])
        tasks = list(Task.objects.filter(user=self.user).order_by("id"))
        self.assertEqual(len(tasks), 2)
        self.assertIn("project:Dayflow", tasks[0].tags)
        self.assertIsNotNone(tasks[0].due_date)
        self.assertEqual(timezone.localtime(tasks[0].due_date).weekday(), 4)
        self.assertEqual(NivaPendingAction.objects.filter(user=self.user).count(), 0)

    def test_no_deadline_saves_as_is(self):
        self._chat("remind me to call the bank")
        self.assertEqual(Task.objects.filter(user=self.user).count(), 0)
        r = self._chat("no deadline")
        self.assertTrue(r["tasksCreated"])
        t = Task.objects.get(user=self.user)
        self.assertEqual(t.title, "Call the bank")
        self.assertIsNone(t.due_date)

    def test_cancel_drops_draft(self):
        self._chat("remind me to call the bank")
        r = self._chat("cancel")
        self.assertFalse(r["tasksCreated"])
        self.assertEqual(Task.objects.filter(user=self.user).count(), 0)
        self.assertEqual(NivaPendingAction.objects.filter(user=self.user).count(), 0)

    def test_complete_explicit_task_saves_directly(self):
        r = self._chat("add task pay electricity bill tomorrow 5pm")
        self.assertTrue(r["tasksCreated"], r["reply"])
        t = Task.objects.get(user=self.user)
        self.assertIsNotNone(t.due_date)
        self.assertNotIn("add task", t.title.lower())

    def test_unrelated_question_drops_pending_and_never_saves(self):
        self._chat("remind me to call the bank")
        r = self._chat("what is a neural network and how does it learn?")
        self.assertFalse(r["tasksCreated"])
        self.assertEqual(Task.objects.filter(user=self.user).count(), 0)
        self.assertEqual(NivaPendingAction.objects.filter(user=self.user).count(), 0)

    def test_ui_add_as_task_button_saves_draft_directly(self):
        from api.niva.services.orchestrator import process_message

        r = process_message(
            "Add this as a task",
            user=self.user,
            history=[],
            force_create_task=True,
            draft_task={"title": "Practice Python", "category": "LEARNING"},
        )
        self.assertTrue(r["tasksCreated"])
        self.assertEqual(Task.objects.get(user=self.user).title, "Practice Python")
