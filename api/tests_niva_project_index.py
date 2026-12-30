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
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self):
        for patch in self._patches:
            patch.stop()

    def test_normal_user_gets_screens_but_no_internals(self):
        from api.niva.services.orchestrator import process_message

        savings = process_message("where do i add a savings goal", user=self.user)
        self.assertTrue(savings["success"])
        self.assertIn("Savings Goals", savings["reply"])
        self.assertIn("Money", savings["reply"])
        self.assertNotIn("api_", savings["reply"])

        for ask in ("which table stores bills", "show me the api endpoints", "what database and backend do you use"):
            reply = process_message(ask, user=self.user)["reply"]
            self.assertIn("only the admin", reply, ask)
            self.assertNotIn("api_", reply)
            self.assertNotIn("/api/", reply)

    def test_admin_gets_tables_but_still_no_api_routes(self):
        from api.niva.services.orchestrator import process_message

        admin, _ = User.objects.get_or_create(username="arju")
        bills = process_message("which table stores bills", user=admin)
        self.assertIn("api_bill", bills["reply"])
        hidden = process_message("show me the api endpoints", user=admin)
        self.assertIn("don’t share API", hidden["reply"])
        self.assertNotIn("/api/", hidden["reply"])

    def test_profile_image_request_does_not_match_a_table(self):
        hits = search_project("Can you send me your profile image I used in the web")
        self.assertFalse(any(h.get("kind") == "model" for h in hits))
