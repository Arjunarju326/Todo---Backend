"""Projects, calendar events, the tag migration, and the ids the PC UI follows."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from django.test import TestCase

from api.models import CalendarEvent, Project, Task
from api.project_links import backfill_links, classify_tags

User = get_user_model()


class TagMappingTests(TestCase):
    def test_markers_are_not_project_names(self):
        self.assertEqual(classify_tags(["niva", "project:Dayflow", "note:4"]), ("Dayflow", False, False))
        self.assertEqual(classify_tags(["Website", "milestone"]), ("Website", False, True))
        self.assertEqual(classify_tags(["event"]), (None, True, False))
        self.assertEqual(classify_tags(["note:1"]), (None, False, False))
        self.assertEqual(classify_tags([]), (None, False, False))

    def test_backfill_keeps_task_text_and_splits_users(self):
        owner = User.objects.create_user("owner", password="x")
        other = User.objects.create_user("other", password="x")
        when = timezone.now()
        tagged = Task.objects.create(
            user=owner,
            title="Ship the site",
            description="Keep this",
            category="WORK",
            tags=["niva", "project:Dayflow", "milestone"],
            due_date=when,
        )
        event_task = Task.objects.create(
            user=owner,
            title="Design review",
            description="Room 2",
            category="WORK",
            tags=["event", "Website"],
            due_date=when,
        )
        note_task = Task.objects.create(
            user=owner,
            title="Bridge note",
            category="PERSONAL",
            tags=["note:1"],
        )
        plain = Task.objects.create(user=owner, title="Review monthly spending", category="WORK", tags=[])
        Task.objects.create(user=other, title="Other site", category="WORK", tags=["project:Dayflow"])

        stats = backfill_links(Task, Project, CalendarEvent)

        tagged.refresh_from_db()
        event_task.refresh_from_db()
        note_task.refresh_from_db()
        plain.refresh_from_db()

        self.assertEqual(tagged.tags, ["niva", "project:Dayflow", "milestone"])
        self.assertEqual(tagged.title, "Ship the site")
        self.assertEqual(tagged.description, "Keep this")
        self.assertEqual(tagged.project.name, "Dayflow")
        self.assertTrue(tagged.is_milestone)
        self.assertIsNone(note_task.project_id)
        self.assertIsNone(plain.project_id)
        self.assertFalse(plain.is_milestone)

        event = CalendarEvent.objects.get(source_task=event_task)
        self.assertEqual(event.title, "Design review")
        self.assertEqual(event.description, "Room 2")
        self.assertEqual(event.starts_at, when)
        self.assertEqual(event.project.name, "Website")
        self.assertEqual(event_task.tags, ["event", "Website"])
        self.assertEqual(event_task.title, "Design review")

        self.assertEqual(Project.objects.filter(user=owner, name="Dayflow").count(), 1)
        self.assertEqual(Project.objects.filter(user=other, name="Dayflow").count(), 1)
        self.assertNotEqual(
            Project.objects.get(user=owner, name="Dayflow").id,
            Project.objects.get(user=other, name="Dayflow").id,
        )
        self.assertGreaterEqual(stats["events"], 1)

    def test_case_variants_join_one_project(self):
        owner = User.objects.create_user("case_owner", password="x")
        Task.objects.create(user=owner, title="One", tags=["Dayflow"])
        Task.objects.create(user=owner, title="Two", tags=["dayflow"])
        backfill_links(Task, Project, CalendarEvent)
        projects = list(Project.objects.filter(user=owner))
        self.assertEqual(len(projects), 1)
        self.assertEqual(projects[0].name.lower(), "dayflow")
        self.assertEqual(Task.objects.filter(user=owner, project=projects[0]).count(), 2)


class ProjectEventApiTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("api_owner", password="x")
        self.other = User.objects.create_user("api_other", password="x")
        self.client = APIClient()
        self.client.force_login(self.owner)

    def test_crud_ownership_and_navigation_ids(self):
        created = self.client.post(
            "/api/projects",
            {"name": "Dayflow", "description": "Desktop", "category": "WORK", "deadline": "2026-12-20T09:00:00+05:30"},
            format="json",
        )
        self.assertEqual(created.status_code, 201)
        project_id = created.data["project"]["_id"]

        duplicate = self.client.post("/api/projects", {"name": "dayflow"}, format="json")
        self.assertEqual(duplicate.status_code, 400)

        task = self.client.post(
            "/api/tasks",
            {"title": "Ship search", "projectId": project_id, "isMilestone": False, "category": "WORK"},
            format="json",
        )
        self.assertEqual(task.status_code, 201)
        self.assertEqual(task.data["task"]["projectId"], project_id)
        self.assertEqual(task.data["task"]["projectName"], "Dayflow")
        task_id = task.data["task"]["_id"]

        missing = self.client.post(
            "/api/tasks",
            {"title": "Nope", "projectId": "999999"},
            format="json",
        )
        self.assertEqual(missing.status_code, 404)
        self.assertFalse(Task.objects.filter(title="Nope").exists())

        event = self.client.post(
            "/api/events",
            {
                "title": "Design review",
                "startsAt": "2026-12-18T15:00:00+05:30",
                "endsAt": "2026-12-18T16:00:00+05:30",
                "category": "WORK",
                "projectId": project_id,
                "sourceTaskId": task_id,
            },
            format="json",
        )
        self.assertEqual(event.status_code, 201)
        event_id = event.data["event"]["_id"]
        self.assertEqual(event.data["event"]["projectId"], project_id)
        self.assertEqual(event.data["event"]["sourceTaskId"], task_id)

        bad_time = self.client.put(
            "/api/events",
            {"id": event_id, "endsAt": "2026-12-18T14:00:00+05:30"},
            format="json",
        )
        self.assertEqual(bad_time.status_code, 400)

        edited = self.client.put(
            "/api/events",
            {"id": event_id, "title": "Design review moved", "startsAt": "2026-12-18T16:00:00+05:30", "endsAt": "2026-12-18T17:00:00+05:30"},
            format="json",
        )
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(edited.data["event"]["title"], "Design review moved")

        listing = self.client.get("/api/events")
        self.assertEqual(listing.data["events"][0]["sourceTaskId"], task_id)
        self.assertEqual(listing.data["events"][0]["projectId"], project_id)

        stranger = APIClient()
        stranger.force_login(self.other)
        self.assertEqual(stranger.get("/api/projects").data["projects"], [])
        self.assertEqual(stranger.get("/api/events").data["events"], [])
        self.assertEqual(stranger.put("/api/projects", {"id": project_id, "name": "Stolen"}, format="json").status_code, 404)
        self.assertEqual(stranger.put("/api/events", {"id": event_id, "title": "Stolen"}, format="json").status_code, 404)
        self.assertEqual(stranger.delete(f"/api/projects?id={project_id}").status_code, 404)
        self.assertEqual(Project.objects.get(id=project_id).name, "Dayflow")

        self.assertEqual(self.client.delete(f"/api/events?id={event_id}").status_code, 200)
        self.assertTrue(Task.objects.filter(id=task_id, user=self.owner).exists())
        self.assertEqual(self.client.delete(f"/api/projects?id={project_id}").status_code, 200)
        kept = Task.objects.get(id=task_id)
        self.assertIsNone(kept.project_id)
        self.assertEqual(kept.title, "Ship search")

    def test_event_tag_on_a_task_creates_an_event_and_leaves_the_task(self):
        response = self.client.post(
            "/api/tasks",
            {"title": "Standup", "tags": ["event"], "dueDate": "2026-12-15T09:00:00+05:30", "category": "PERSONAL"},
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        task = Task.objects.get(id=response.data["task"]["_id"])
        self.assertEqual(task.tags, ["event"])
        event = CalendarEvent.objects.get(source_task=task)
        self.assertEqual(event.user, self.owner)
        self.assertEqual(event.title, "Standup")
        self.assertIsNotNone(event.starts_at)
