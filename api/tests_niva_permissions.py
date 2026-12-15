"""Niva workflow and tool-permission tests."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from api.niva.permissions import check_tool_permission
from api.niva.services.tool_executor import execute_tools
from api.niva.services.workflow import validate_arguments, verify_result

User = get_user_model()


class PermissionDecisionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("niva_perm", password="x")

    def test_own_data_read_and_write_are_allowed(self):
        for tool, intent in (
            ("task_list", "task.list"),
            ("task_create", "task.create"),
            ("spending_summary", "finance.summary"),
            ("memory_save", "memory.save"),
        ):
            decision = check_tool_permission(
                self.user, tool, message="hello", intent={"primary_intent": intent}
            )
            self.assertTrue(decision.allowed, tool)
            self.assertEqual(decision.scope, "own")

    def test_signed_out_user_is_refused(self):
        decision = check_tool_permission(None, "task_list", message="tasks")
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "unauthenticated")

    def test_raw_sql_tool_is_refused(self):
        decision = check_tool_permission(
            self.user, "run_sql", message="drop table", intent={"primary_intent": "chat.general"}
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "forbidden_tool")

    def test_admin_tool_is_refused_for_a_normal_user(self):
        decision = check_tool_permission(
            self.user, "users_list", message="list users", intent={"primary_intent": "admin.users"}
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "admin_only")

    def test_forgetting_a_memory_needs_an_explicit_request(self):
        vague = check_tool_permission(
            self.user,
            "memory_archive",
            message="what is the weather",
            intent={"primary_intent": "chat.general"},
        )
        self.assertFalse(vague.allowed)
        self.assertEqual(vague.reason, "not_explicit")

        clear = check_tool_permission(
            self.user,
            "memory_archive",
            message="forget my old nickname",
            intent={"primary_intent": "memory.forget"},
        )
        self.assertTrue(clear.allowed)


class WorkflowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("niva_flow", password="x")

    def test_bad_argument_stops_before_the_handler(self):
        called = {"n": 0}

        def handler(**_kwargs):
            called["n"] += 1
            return {"ok": True, "user_message": "should not run"}

        from api.niva.services.workflow import run_tool

        result = run_tool(
            "add_transaction",
            handler=handler,
            user=self.user,
            message="add lunch",
            intent={"primary_intent": "finance.add", "entities": {}},
            args={"amount": "lots"},
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["workflow_status"], "invalid_args")
        self.assertEqual(called["n"], 0)
        self.assertEqual(result["workflow"][:2], ["validate_name", "validate_arguments"])

    def test_allowed_tool_runs_and_is_verified(self):
        from api.niva.services.workflow import run_tool

        result = run_tool(
            "task_list",
            handler=lambda **_kwargs: {"ok": True, "user_message": "No open tasks.", "data": {"tasks": []}},
            user=self.user,
            message="what are my tasks",
            intent={"primary_intent": "task.list", "entities": {}},
            args={},
        )
        self.assertTrue(result["ok"])
        self.assertTrue(result["verified"])
        self.assertEqual(
            result["workflow"],
            [
                "validate_name",
                "validate_arguments",
                "check_permissions",
                "check_confirmation",
                "execute",
                "verify_result",
            ],
        )

    def test_unverified_result_is_not_reported_as_done(self):
        checked = verify_result("task_create", {"user_message": "Done!"})
        self.assertFalse(checked["ok"])
        self.assertFalse(checked["verified"])

    def test_enum_argument_is_rejected(self):
        _cleaned, error = validate_arguments("add_transaction", {"amount": 10, "type": "GIFT"})
        self.assertIn("type", error)

    def test_executor_denies_sql_and_still_runs_own_data_tools(self):
        denied = execute_tools(
            ["run_sql"],
            user=self.user,
            message="delete everything",
            intent={"primary_intent": "chat.general", "entities": {}},
        )
        self.assertEqual(len(denied), 1)
        self.assertFalse(denied[0]["ok"])
        self.assertIn("workflow", denied[0])

        listed = execute_tools(
            ["task_list"],
            user=self.user,
            message="show my tasks",
            intent={"primary_intent": "task.list", "entities": {}},
        )
        self.assertTrue(listed[0]["ok"])
        self.assertEqual(listed[0]["permission"]["status"], "allow")


class PermissionsApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("niva_api", password="x")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_permissions_endpoint_lists_workflow_and_own_scope(self):
        res = self.client.get("/api/niva/permissions")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["success"])
        steps = [row["step"] for row in body["workflow"]]
        self.assertEqual(steps[0], "validate_name")
        self.assertIn("check_permissions", steps)
        self.assertIn("verify_result", steps)
        tools = {row["tool"]: row for row in body["permissions"]}
        self.assertTrue(tools["task_list"]["granted"])
        self.assertEqual(tools["task_list"]["scope"], "own")
        self.assertFalse(tools["users_list"]["granted"])
