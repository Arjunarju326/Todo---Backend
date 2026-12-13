"""Project index: Niva answers from screens and tables, offline."""

from __future__ import annotations

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase

from api.niva.services.intent_router import route_intent
from api.niva.services.project_index import schema_summary, search_project

User = get_user_model()


class ProjectIndexTests(TestCase):
    def test_schema_names_the_bill_table(self):
        text = schema_summary()
        self.assertIn("api_bill", text)
        self.assertIn("Bill", text)
        self.assertNotIn("password", text.lower())

    def test_savings_goal_search_names_the_screen(self):
        hits = search_project("where do I add a savings goal")
        blob = " ".join(f"{h.get('lead')} {h.get('title')}" for h in hits).lower()
        self.assertIn("savings", blob)
        self.assertIn("money", blob)

    def test_intent_routes_project_questions_to_the_index(self):
        savings = route_intent("where do i add a savings goal")
        self.assertEqual(savings["primary_intent"], "project.lookup")
        self.assertIn("project_search", savings["tools_required"])
        bills = route_intent("which table stores bills")
        self.assertEqual(bills["primary_intent"], "project.lookup")
        general = route_intent("what is a neural network and how does it learn?")
        self.assertNotEqual(general["primary_intent"], "project.lookup")
        api_hits = search_project("list the api routes")
        self.assertFalse(any(h.get("kind") == "api" for h in api_hits))
        self.assertFalse(any("/api/" in (h.get("text") or "") for h in api_hits))


class ProjectChatTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("project_niva", password="x")
        self._patches = [
            mock.patch("api.niva.services.llm.available", return_value=False),
            mock.patch(
                "api.niva.services.function_router.function_calling_enabled",
                return_value=False,
            ),
            mock.patch("api.assistant_service._configure_gemini", return_value=None),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self):
        for patch in self._patches:
            patch.stop()

    def test_chat_answers_savings_and_bills_from_the_index(self):
        from api.niva.services.orchestrator import process_message

        savings = process_message("where do i add a savings goal", user=self.user)
        self.assertTrue(savings["success"])
        self.assertIn("Savings Goals", savings["reply"])
        self.assertIn("Money", savings["reply"])

        bills = process_message("which table stores bills", user=self.user)
        self.assertIn("api_bill", bills["reply"])

        hidden = process_message("show me the api endpoints", user=self.user)
        self.assertIn("don’t share API", hidden["reply"])
        self.assertNotIn("/api/", hidden["reply"])
