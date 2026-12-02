"""Regressions found by the live scenario run (real Gemini + Tavily)."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from api.models import AssistantMemory, Task, Transaction
from api.tests_niva_v4 import _OfflineMixin

User = get_user_model()


def say(user, msg, history=None):
    from api.niva.services.orchestrator import process_message

    return process_message(msg, user=user, history=history or [])


class CompleteTaskMatchingTests(_OfflineMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("c_user", password="x")
        self._start_offline()
        Task.objects.create(user=self.user, title="Weekly report 3", status="TODO")
        Task.objects.create(user=self.user, title="Weekly report 2", status="TODO")
        Task.objects.create(user=self.user, title="Call the dentist", status="TODO")

    def tearDown(self):
        self._stop_offline()

    def test_matches_by_keyword_not_first_task(self):
        r = say(self.user, "mark the dentist task as done")
        self.assertIn("dentist", r["reply"].lower())
        self.assertEqual(Task.objects.get(title="Call the dentist").status, "DONE")
        self.assertEqual(Task.objects.filter(status="DONE").count(), 1)

    def test_numbered_title(self):
        say(self.user, "mark weekly report 2 as done")
        self.assertEqual(Task.objects.get(title="Weekly report 2").status, "DONE")
        self.assertEqual(Task.objects.get(title="Weekly report 3").status, "TODO")

    def test_unknown_task_asks_instead_of_guessing(self):
        r = say(self.user, "mark the spaceship task as done")
        self.assertEqual(Task.objects.filter(status="DONE").count(), 0)
        self.assertIn("which", r["reply"].lower())


class MultiTaskTests(_OfflineMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("m_user", password="x")
        self._start_offline()

    def tearDown(self):
        self._stop_offline()

    def test_list_with_shared_deadline_saves_three_tasks(self):
        r = say(self.user, "add three tasks: book flights, renew passport, pack bags - all by next week")
        self.assertTrue(r.get("tasksCreated") or Task.objects.filter(user=self.user).count() == 3, r["reply"])
        titles = sorted(Task.objects.filter(user=self.user).values_list("title", flat=True))
        self.assertEqual(titles, ["Book flights", "Pack bags", "Renew passport"])
        self.assertTrue(all(t.due_date for t in Task.objects.filter(user=self.user)))

    def test_request_after_question_drops_pending(self):
        say(self.user, "add task: buy groceries")  # asks for a deadline
        r = say(self.user, "tell me a joke")
        self.assertNotIn("Before I save", r["reply"])
        self.assertEqual(Task.objects.filter(user=self.user).count(), 0)


class FinanceWindowTests(_OfflineMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("f_user", password="x")
        self._start_offline()

    def tearDown(self):
        self._stop_offline()

    def test_uses_last_30_days_when_this_month_is_empty(self):
        # Always last month's data regardless of today's date.
        d = timezone.now().replace(day=1) - timedelta(days=3)
        Transaction.objects.create(user=self.user, title="Salary", type="INCOME", amount=60000, category="SALARY", date=d)
        Transaction.objects.create(user=self.user, title="Rent", type="EXPENSE", amount=18000, category="RENT", date=d)
        from api.niva.services.finance_coach import analyze_budget

        now = timezone.localtime()
        a = analyze_budget(self.user)
        if (now - d).days <= 30:
            self.assertTrue(a["has_data"])
            self.assertEqual(a["income"], 60000)
            self.assertIn("30 days", a["period_label"])

    def test_overspending_question_routes_to_coach_with_numbers(self):
        now = timezone.now()
        Transaction.objects.create(user=self.user, title="Salary", type="INCOME", amount=50000, category="SALARY", date=now)
        Transaction.objects.create(user=self.user, title="Zomato", type="EXPENSE", amount=9000, category="FOOD", date=now)
        r = say(self.user, "am I overspending on food?")
        self.assertEqual(r["intent"], "finance.coach")
        self.assertIn("9,000", r["reply"])

    def test_bitcoin_question_gets_risk_answer_and_disclaimer(self):
        r = say(self.user, "is bitcoin a good investment right now?")
        self.assertEqual(r["intent"], "finance.coach")
        self.assertIn("not a licensed", r["reply"].lower())

    def test_gold_price_is_still_a_live_lookup(self):
        r = say(self.user, "what is the gold price today in india?")
        self.assertNotEqual(r["intent"], "finance.coach")


class RoutingAndMemoryTests(_OfflineMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("r_user", password="x")
        self._start_offline()

    def tearDown(self):
        self._stop_offline()

    def test_pending_today_is_a_task_list(self):
        Task.objects.create(user=self.user, title="Pay rent", status="TODO", due_date=timezone.now())
        r = say(self.user, "what's pending for today?")
        self.assertEqual(r["intent"], "task.list")

    def test_recall_does_not_repeat_or_stay_first_person(self):
        AssistantMemory.objects.create(
            user=self.user,
            title="my sister's birthday is on 14 March",
            content="my sister's birthday is on 14 March",
            category="general",
        )
        from api.assistant_service import _natural_memory_answer

        mem = AssistantMemory.objects.get(user=self.user)
        ans = _natural_memory_answer("when is my sister's birthday?", mem)
        self.assertEqual(ans.lower().count("birthday is on 14 march"), 1)
        self.assertTrue(ans.startswith("Your sister"))

    def test_what_do_you_know_about_me_lists_memories(self):
        AssistantMemory.objects.create(
            user=self.user, title="Saving for a bike", content="Saving for a bike, 60000 by March", category="goal"
        )
        r = say(self.user, "what do you know about me?")
        self.assertIn("bike", r["reply"].lower())

    def test_extractor_offline_fallback_learns_obvious_goal(self):
        from api.niva.services.memory.extractor import extract_and_save

        ids = extract_and_save(self.user, "I'm saving for a bike, 60000 by March", "")
        self.assertTrue(ids)
        self.assertIn("bike", AssistantMemory.objects.get(id=ids[0]).content.lower())


class NameAndCompoundTests(_OfflineMixin, TestCase):
    def setUp(self):
        self.user = User.objects.create_user("n_user", password="x")
        self._start_offline()

    def tearDown(self):
        self._stop_offline()

    def test_activity_is_not_a_name(self):
        from api.assistant_service import _parse_name_memory_specs

        for text in (
            "I'm saving for a bike, 60000 by March",
            "i am tired today",
            "I'm not sure about this",
            "i am planning a trip",
        ):
            self.assertEqual(_parse_name_memory_specs(text), [], text)
        specs = _parse_name_memory_specs("I am Arjun")
        self.assertEqual(specs[0]["content"], "Name is Arjun.")

    def test_question_plus_task_answers_and_starts_intake(self):
        r = say(self.user, "what's the capital of France? also add milk to my list")
        self.assertIn("Before I save", r["reply"])
        self.assertIn("Milk", r["reply"])
        from api.models import NivaPendingAction

        self.assertEqual(NivaPendingAction.objects.filter(user=self.user).count(), 1)

    def test_task_title_drops_list_phrase(self):
        from api.niva.services.task_intake import _clean_title

        self.assertEqual(_clean_title("add milk to my list"), "Milk")
        self.assertEqual(_clean_title("add buy bread to my to-do list"), "Buy bread")


class NoCannedAnswersTests(_OfflineMixin, TestCase):
    """With the model offline, Niva must answer from real data only — no canned plans or fake news."""

    def setUp(self):
        self.user = User.objects.create_user("nc_user", password="x")
        self._start_offline()
        now = timezone.now()
        Transaction.objects.create(user=self.user, title="Salary", type="INCOME", amount=60000, category="SALARY", date=now)
        Transaction.objects.create(user=self.user, title="Rent", type="EXPENSE", amount=18000, category="RENT", date=now)

    def tearDown(self):
        self._stop_offline()

    def test_briefing_fallback_has_no_fake_news(self):
        from api.assistant_service import _fallback_briefing

        snap = {"overdue": [], "due_today": [], "overdue_count": 0, "due_today_count": 0, "open_count": 0}
        self.assertEqual(_fallback_briefing({"user_name": "A", "role": "x", "location": "y"}, snap)["newsBite"], "")

    def test_finance_fallback_has_no_fixed_plan(self):
        from api.niva.services.finance_coach import _fallback_advice, analyze_budget

        text = _fallback_advice(analyze_budget(self.user), None, "how should I manage my money?")
        for canned in ("Pay yourself first", "Nifty 50", "Safe, low return", "weekly cap", "5–10%"):
            self.assertNotIn(canned, text)
        self.assertIn("18,000", text)  # real numbers still shown

    def test_emergency_fund_answer_is_computed_not_recited(self):
        from api.niva.services.finance_coach import _focused_fallback, analyze_budget

        text = _focused_fallback(analyze_budget(self.user), None, "how much emergency fund do I need?")
        self.assertIn("emergency-fund target", text)
        self.assertIn("not a licensed", text.lower())


class CleanSnippetTests(TestCase):
    def test_strips_markdown_images_and_json(self):
        from api.niva.services.research.citations import clean_snippet, format_research_reply

        self.assertEqual(clean_snippet('{"location": {"name": "x"}}'), "")
        out = clean_snippet("# top news\n\n## Modi leaves for Thailand\n\nImage 30: featured-img\nPublished on Apr 3")
        self.assertNotIn("#", out)
        self.assertNotIn("Image 30", out)
        reply = format_research_reply(
            {"answer": "The sources do not provide a list of headlines.", "results": [{"title": "T", "content": "Body text.", "url": "https://x.y"}]}
        )
        self.assertNotIn("do not provide", reply)
