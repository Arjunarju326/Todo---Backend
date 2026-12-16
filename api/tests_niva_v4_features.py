"""Niva v4 feature tests: finance coach, insights, feedback, knowledge, extractor, news, API."""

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
    Task,
    TaskStatus,
    Transaction,
)
from api.tests_niva_v4 import _OfflineMixin

User = get_user_model()


# ── finance coach ──────────────────────────────────────────────────────────


class FinanceCoachTests(_OfflineMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("fin_user", password="x")
        self._start_offline()
        now = timezone.now()
        Transaction.objects.create(user=self.user, title="Salary", type="INCOME", amount=50000, category="SALARY", date=now)
        Transaction.objects.create(user=self.user, title="Rent", type="EXPENSE", amount=15000, category="RENT", date=now)
        Transaction.objects.create(user=self.user, title="Food", type="EXPENSE", amount=8000, category="FOOD", date=now)
        Transaction.objects.create(user=self.user, title="Movies", type="EXPENSE", amount=7000, category="ENTERTAINMENT", date=now)

    def tearDown(self):
        self._stop_offline()

    def test_analyze_budget_uses_real_numbers(self):
        from api.niva.services.finance_coach import analyze_budget

        a = analyze_budget(self.user)
        self.assertEqual(a["income"], 50000)
        self.assertEqual(a["spent_this_month"], 30000)
        self.assertEqual(a["savings_rate_pct"], 40.0)
        r = a["rule_50_30_20"]
        self.assertEqual(r["needs_pct"], 46.0)  # rent + food
        self.assertEqual(r["wants_pct"], 14.0)  # entertainment
        self.assertEqual(a["suggested_monthly_save"], 10000.0)
        self.assertGreater(a["emergency_fund_target"], 0)

    def test_manage_money_question_uses_my_numbers_and_disclaimer(self):
        from api.niva.services.orchestrator import process_message

        with mock.patch("api.niva.services.finance_coach._live_rates", return_value=None):
            r = process_message("how should I manage my money?", user=self.user, history=[])
        self.assertEqual(r["intent"], "finance.coach")
        text = r["reply"]
        self.assertIn("50,000", text)  # income
        self.assertIn("30,000", text)  # spend
        self.assertIn("emergency", text.lower())
        self.assertIn("rate-limited", text.lower())  # offline: honest note, no canned plan
        self.assertIn("not a licensed", text.lower())

    def test_where_to_invest_routes_to_coach(self):
        from api.niva.services.intent_router import route_intent

        for q in ("where should I invest?", "how can i save more money", "give me financial advice"):
            self.assertEqual(route_intent(q)["primary_intent"], "finance.coach", q)
        # a plain definition is still a doubt, not coaching
        self.assertNotEqual(route_intent("what is a SIP?")["primary_intent"], "finance.coach")


# ── insights / behaviour prediction ────────────────────────────────────────


class InsightsTests(_OfflineMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ins_user", password="x")
        self._start_offline()

    def tearDown(self):
        self._stop_offline()

    def _friday(self, weeks_ago):
        now = timezone.localtime()
        d = now - timedelta(days=(now.weekday() - 4) % 7 + 7 * weeks_ago + 7)
        return d.replace(hour=12, minute=0, second=0, microsecond=0)

    def test_detects_missed_friday_deadlines(self):
        for w in range(4):  # 4 Fridays, all missed
            Task.objects.create(user=self.user, title=f"Fri task {w}", due_date=self._friday(w), status=TaskStatus.TODO)
        from api.niva.services.insights import compute_insights

        kinds = {i["kind"]: i for i in compute_insights(self.user)}
        self.assertIn("task.weekday_miss", kinds)
        self.assertIn("Friday", kinds["task.weekday_miss"]["text"])

    def test_detects_rising_category(self):
        now = timezone.now()
        for m in (40, 70, 100):  # ~₹1000/month earlier
            Transaction.objects.create(user=self.user, title="Snacks", type="EXPENSE", amount=1000, category="FOOD", date=now - timedelta(days=m))
        Transaction.objects.create(user=self.user, title="Dining", type="EXPENSE", amount=4000, category="FOOD", date=now - timedelta(days=3))
        Transaction.objects.create(user=self.user, title="Fuel", type="EXPENSE", amount=500, category="TRANSPORT", date=now - timedelta(days=2))
        from api.niva.services.insights import compute_insights

        rising = [i for i in compute_insights(self.user) if i["kind"] == "spend.rising"]
        self.assertTrue(rising)
        self.assertIn("Food", rising[0]["text"])

    def test_habits_question_after_refresh_mentions_pattern(self):
        for w in range(4):
            Task.objects.create(user=self.user, title=f"t{w}", due_date=self._friday(w), status=TaskStatus.TODO)
        from api.niva.services.insights import refresh_insights
        from api.niva.services.orchestrator import process_message

        refresh_insights(self.user)
        r = process_message("what are my habits?", user=self.user, history=[])
        self.assertEqual(r["intent"], "insights.recall")
        self.assertIn("Friday", r["reply"])

    def test_context_for_prompt_includes_insights(self):
        NivaInsight.objects.create(user=self.user, kind="task.weekday_miss", text="You usually miss Friday deadlines.", importance=9)
        from api.niva.services.learning_context import context_for_prompt

        self.assertIn("miss Friday", context_for_prompt(self.user, "plan my week"))


# ── feedback loop ──────────────────────────────────────────────────────────


class FeedbackTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("fb_user", password="x")

    def test_correction_comes_back_as_avoid_mistake(self):
        from api.niva.services.feedback import avoid_mistakes_text, record_feedback

        record_feedback(
            self.user, rating=-1,
            user_message="what is the emergency fund target for me",
            reply="Keep 1 month of expenses.",
            correction="Use 6 months of expenses, not 1.",
        )
        txt = avoid_mistakes_text(self.user, "what should my emergency fund target be")
        self.assertIn("6 months", txt)
        # unrelated question gets nothing
        self.assertEqual(avoid_mistakes_text(self.user, "plan my gym schedule"), "")

    def test_thumbs_up_is_not_an_avoid_rule(self):
        from api.niva.services.feedback import avoid_mistakes_text, record_feedback

        record_feedback(self.user, rating=1, user_message="emergency fund target", reply="ok")
        self.assertEqual(avoid_mistakes_text(self.user, "emergency fund target"), "")


# ── knowledge base ─────────────────────────────────────────────────────────


class KnowledgeTests(_OfflineMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("kb_user", password="x")
        self._start_offline()

    def tearDown(self):
        self._stop_offline()

    def test_learn_store_and_recall(self):
        from api.niva.services.knowledge import knowledge_text, learn_topic

        fake = {
            "answer": "PPF currently pays a government-set rate reviewed quarterly.",
            "results": [{"title": "PPF rate", "url": "https://example.org/ppf", "content": "PPF interest rate"}],
            "query": "ppf",
        }
        with mock.patch("api.niva.services.research.tavily.search", return_value=fake), mock.patch(
            "api.assistant_service.embed_query", return_value=[]
        ):
            k = learn_topic(self.user, "PPF interest rate India")
        self.assertIsNotNone(k)
        self.assertEqual(k.source_url, "https://example.org/ppf")
        self.assertEqual(NivaKnowledge.objects.filter(user=self.user).count(), 1)
        with mock.patch("api.assistant_service.embed_query", return_value=[]):
            txt = knowledge_text(self.user, "is the PPF interest rate good for me")
        self.assertIn("PPF", txt)
        self.assertIn("example.org", txt)

    def test_topics_follow_the_user(self):
        from api.niva.services.knowledge import FINANCE_TOPIC, topics_for_user

        self.assertEqual(topics_for_user(self.user), [])
        Transaction.objects.create(user=self.user, title="x", type="EXPENSE", amount=10, category="FOOD")
        self.assertIn(FINANCE_TOPIC, topics_for_user(self.user))


# ── auto memory extraction ─────────────────────────────────────────────────


class ExtractorTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("mem_user", password="x")

    def test_skips_questions_and_small_talk(self):
        from api.niva.services.memory.extractor import should_extract

        self.assertFalse(should_extract("what is machine learning and how does it work?"))
        self.assertFalse(should_extract("hi niva"))
        self.assertTrue(should_extract("I'm saving for a bike, ₹60,000 by March."))

    def test_saves_goal_and_dedupes(self):
        from api.models import AssistantMemory
        from api.niva.services.memory.extractor import extract_and_save

        fact = [{"title": "Bike goal", "content": "Saving ₹60,000 for a bike by March", "tags": ["goal"], "importance": 8}]
        msg = "I'm saving for a bike, ₹60,000 by March."
        with (
            mock.patch("api.niva.services.memory.extractor.extract_facts", return_value=fact),
            mock.patch(
                "api.niva.services.memory.extractor.extract_facts_and_graph",
                return_value={"facts": fact, "entities": [], "relations": []},
            ),
        ):
            first = extract_and_save(self.user, msg)
            second = extract_and_save(self.user, msg)
        self.assertEqual(len(first), 1)
        self.assertEqual(first, second)  # same memory refreshed, not duplicated
        mems = AssistantMemory.objects.filter(user=self.user)
        self.assertEqual(mems.count(), 1)
        self.assertEqual(mems[0].category, "goal")
        self.assertEqual(mems[0].importance, 8)
        self.assertFalse(mems[0].explicit)


# ── live news ──────────────────────────────────────────────────────────────


class NewsTests(_OfflineMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("news_user", password="x")
        self._start_offline()

    def tearDown(self):
        self._stop_offline()

    def test_query_building(self):
        from api.niva.services.tools.research_tools import news_query_for

        self.assertEqual(news_query_for("today's news"), "top news headlines today India")
        self.assertEqual(news_query_for("tell me the latest tech news"), "tech news today")
        self.assertEqual(news_query_for("news about ISRO"), "ISRO news today")

    def test_todays_news_calls_live_search_and_cites_sources(self):
        from api.niva.services.orchestrator import process_message

        fake = {
            "answer": "Markets rose today.",
            "results": [{"title": "Markets rise", "url": "https://news.example/a", "content": "Sensex up 1%"}],
            "query": "x",
        }
        with mock.patch("api.niva.services.tools.research_tools.search", return_value=fake) as s:
            r = process_message("today's news", user=self.user, history=[])
        s.assert_called_once()
        self.assertEqual(s.call_args.kwargs.get("topic"), "news")
        self.assertEqual(r["intent"], "research.news")
        self.assertEqual(r["sources"][0]["url"], "https://news.example/a")

    def test_news_never_made_up_when_search_fails(self):
        from api.niva.services.orchestrator import process_message

        with mock.patch("api.niva.services.tools.research_tools.search", return_value=None):
            r = process_message("what's the latest news today", user=self.user, history=[])
        self.assertIn("won’t guess", r["reply"])
        self.assertEqual(r["sources"], [])

    def test_time_sensitive_questions_route_to_search(self):
        from api.niva.services.intent_router import route_intent

        for q in ("gold rate today", "current PPF interest rate", "what's the weather today"):
            self.assertEqual(route_intent(q)["primary_intent"], "research.web", q)


# ── HTTP API ───────────────────────────────────────────────────────────────


class ApiTests(_OfflineMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("api_user", password="x")
        self.client.force_login(self.user)
        self._start_offline()

    def tearDown(self):
        self._stop_offline()

    def test_sync_refreshes_insights(self):
        for w in range(4):
            d = timezone.now() - timedelta(days=7 * (w + 1))
            Task.objects.create(user=self.user, title=f"t{w}", due_date=d, status=TaskStatus.TODO)
        res = self.client.post("/api/niva/sync", {"learn": False}, content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["dataSeen"]["tasksOpen"], 4)
        self.assertEqual(NivaInsight.objects.filter(user=self.user).count(), len(body["insights"]))

    def test_feedback_endpoint(self):
        res = self.client.post(
            "/api/niva/feedback",
            {"rating": -1, "message": "q", "reply": "bad", "correction": "do better"},
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()["down"], 1)
        self.assertEqual(NivaFeedback.objects.get(user=self.user).correction, "do better")
        bad = self.client.post("/api/niva/feedback", {"rating": "x"}, content_type="application/json")
        self.assertEqual(bad.status_code, 400)

    def test_news_endpoint_returns_live_cards(self):
        fake = {"answer": "", "results": [{"title": "Headline A", "url": "https://n.example/1", "content": "blurb"}], "query": "q"}
        with mock.patch("api.niva.services.tools.research_tools.search", return_value=fake):
            res = self.client.get("/api/niva/news")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["live"])
        self.assertEqual(res.json()["items"][0]["title"], "Headline A")
