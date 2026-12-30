"""CSRF is required for session-authenticated writes, including login."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from api.models import Task

User = get_user_model()


class AuthCsrfTests(TestCase):
    def setUp(self):
        self.password = "csrf-test-pass"
        self.user = User.objects.create_user("csrf_user", password=self.password)
        self.client = APIClient(enforce_csrf_checks=True)

    def _csrf(self) -> str:
        res = self.client.get("/api/auth/csrf")
        self.assertEqual(res.status_code, 200)
        token = self.client.cookies.get("csrftoken")
        self.assertIsNotNone(token)
        return token.value

    def test_login_without_csrf_fails(self):
        res = self.client.post(
            "/api/auth/login",
            {"username": "csrf_user", "password": self.password},
            format="json",
        )
        self.assertEqual(res.status_code, 403)

    def test_login_with_csrf_succeeds(self):
        token = self._csrf()
        res = self.client.post(
            "/api/auth/login",
            {"username": "csrf_user", "password": self.password},
            format="json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.data.get("success"))

    def test_task_create_without_csrf_fails(self):
        token = self._csrf()
        login = self.client.post(
            "/api/auth/login",
            {"username": "csrf_user", "password": self.password},
            format="json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(login.status_code, 200)
        res = self.client.post(
            "/api/tasks",
            {"title": "CSRF blocked task"},
            format="json",
        )
        self.assertEqual(res.status_code, 403)
        self.assertFalse(Task.objects.filter(title="CSRF blocked task").exists())

    def test_task_create_with_csrf_succeeds(self):
        token = self._csrf()
        login = self.client.post(
            "/api/auth/login",
            {"username": "csrf_user", "password": self.password},
            format="json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(login.status_code, 200)
        token = self.client.cookies.get("csrftoken").value
        res = self.client.post(
            "/api/tasks",
            {"title": "CSRF allowed task"},
            format="json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertIn(res.status_code, (200, 201))
        self.assertTrue(Task.objects.filter(user=self.user, title="CSRF allowed task").exists())
