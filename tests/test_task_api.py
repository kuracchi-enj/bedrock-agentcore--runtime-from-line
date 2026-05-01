import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace


MODULE_PATH = Path(__file__).resolve().parents[1] / "infra" / "lambda_task_api" / "handler.py"


class FakeKeyCondition:
    def __init__(self, attribute_name, value):
        self.attribute_name = attribute_name
        self.value = value


class FakeKeyBuilder:
    def __init__(self, attribute_name):
        self.attribute_name = attribute_name

    def eq(self, value):
        return FakeKeyCondition(self.attribute_name, value)


class FakeTaskTable:
    def __init__(self):
        self.items = {}

    def put_item(self, Item):
        self.items[Item["task_id"]] = dict(Item)

    def get_item(self, Key):
        item = self.items.get(Key["task_id"])
        if item is None:
            return {}
        return {"Item": dict(item)}

    def query(self, IndexName, KeyConditionExpression, ScanIndexForward):
        items = [
            dict(item)
            for item in self.items.values()
            if item.get(KeyConditionExpression.attribute_name) == KeyConditionExpression.value
        ]
        items.sort(key=lambda item: item["created_at"], reverse=not ScanIndexForward)
        return {"Items": items}

    def delete_item(self, Key, ConditionExpression=None):
        task_id = Key["task_id"]
        if task_id not in self.items:
            raise FakeClientError("ConditionalCheckFailedException")
        del self.items[task_id]


class FakeLookupTable:
    def __init__(self, key_name):
        self.key_name = key_name
        self.items = {}

    def put_item(self, Item):
        self.items[Item[self.key_name]] = dict(Item)

    def get_item(self, Key):
        key_value = Key[self.key_name]
        item = self.items.get(key_value)
        if item is None:
            return {}
        return {"Item": dict(item)}


class FakeClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class TaskApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("task_api_handler", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)

        fake_boto3 = ModuleType("boto3")
        fake_boto3.resource = lambda *args, **kwargs: None

        fake_conditions = ModuleType("boto3.dynamodb.conditions")
        fake_conditions.Key = FakeKeyBuilder

        fake_botocore_exceptions = ModuleType("botocore.exceptions")
        fake_botocore_exceptions.ClientError = FakeClientError

        original_modules = {
            "boto3": sys.modules.get("boto3"),
            "boto3.dynamodb": sys.modules.get("boto3.dynamodb"),
            "boto3.dynamodb.conditions": sys.modules.get("boto3.dynamodb.conditions"),
            "botocore.exceptions": sys.modules.get("botocore.exceptions"),
        }

        sys.modules["boto3"] = fake_boto3
        sys.modules["boto3.dynamodb"] = ModuleType("boto3.dynamodb")
        sys.modules["boto3.dynamodb.conditions"] = fake_conditions
        sys.modules["botocore.exceptions"] = fake_botocore_exceptions
        try:
            spec.loader.exec_module(module)
        finally:
            for name, original in original_modules.items():
                if original is None:
                    del sys.modules[name]
                else:
                    sys.modules[name] = original
        cls.handler = module

    def setUp(self):
        os.environ["TASK_TABLE_NAME"] = "tasks"
        os.environ["TASKS_USER_CREATED_AT_INDEX_NAME"] = "user_id-created_at-index"
        os.environ["USERS_TABLE_NAME"] = "users"
        os.environ["USER_IDENTITY_LINKS_TABLE_NAME"] = "user-identity-links"

        self.tasks_table = FakeTaskTable()
        self.users_table = FakeLookupTable("user_id")
        self.identity_links_table = FakeLookupTable("provider_identity_key")
        self.handler.table = lambda: self.tasks_table
        self.handler.users_table = lambda: self.users_table
        self.handler.user_identity_links_table = lambda: self.identity_links_table

        self.users_table.put_item(
            Item={
                "user_id": "internal-user-1",
                "display_name": "Kuracchi",
                "status": "active",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )
        self.identity_links_table.put_item(
            Item={
                "provider_identity_key": "LINE#U123",
                "provider": "line",
                "provider_user_id": "U123",
                "user_id": "internal-user-1",
                "created_at": "2026-05-01T00:00:00+00:00",
            }
        )
        self.identity_links_table.put_item(
            Item={
                "provider_identity_key": "LINE#U999",
                "provider": "line",
                "provider_user_id": "U999",
                "user_id": "internal-user-2",
                "created_at": "2026-05-01T00:00:00+00:00",
            }
        )
        self.users_table.put_item(
            Item={
                "user_id": "internal-user-2",
                "display_name": "Other",
                "status": "active",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )

        timestamps = iter(
            [
                "2026-05-01T00:00:00+00:00",
                "2026-05-01T00:00:00+00:00",
                "2026-05-01T01:00:00+00:00",
                "2026-05-01T02:00:00+00:00",
            ]
        )
        task_ids = iter(["task-1", "task-2"])

        self.handler.utc_now_iso = lambda: next(timestamps)
        self.handler.uuid.uuid4 = lambda: next(task_ids)

    def invoke(self, event):
        return self.handler.main(event, SimpleNamespace(aws_request_id="ctx-1"))

    def parse_body(self, response):
        if not response["body"]:
            return None
        return json.loads(response["body"])

    def auth_headers(self, provider_user_id="U123"):
        return {
            "X-Provider-Type": "line",
            "X-Provider-User-Id": provider_user_id,
        }

    def test_create_task_resolves_user_from_headers(self):
        response = self.invoke(
            {
                "resource": "/tasks",
                "httpMethod": "POST",
                "headers": self.auth_headers(),
                "body": json.dumps({"title": "Buy milk"}),
            }
        )

        self.assertEqual(response["statusCode"], 201)
        body = self.parse_body(response)
        self.assertEqual(body["taskId"], "task-1")
        self.assertNotIn("userId", body)
        self.assertEqual(body["status"], "todo")
        self.assertEqual(self.tasks_table.items["task-1"]["user_id"], "internal-user-1")

    def test_list_tasks_requires_identity_and_filters_by_status(self):
        self.tasks_table.put_item(
            Item={
                "task_id": "task-1",
                "user_id": "internal-user-1",
                "title": "Task A",
                "description": "",
                "status": "done",
                "due_date": "",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )
        self.tasks_table.put_item(
            Item={
                "task_id": "task-2",
                "user_id": "internal-user-1",
                "title": "Task B",
                "description": "",
                "status": "todo",
                "due_date": "",
                "created_at": "2026-05-01T01:00:00+00:00",
                "updated_at": "2026-05-01T01:00:00+00:00",
            }
        )

        missing_identity = self.invoke(
            {
                "resource": "/tasks",
                "httpMethod": "GET",
                "queryStringParameters": {},
            }
        )
        self.assertEqual(missing_identity["statusCode"], 401)

        response = self.invoke(
            {
                "resource": "/tasks",
                "httpMethod": "GET",
                "headers": self.auth_headers(),
                "queryStringParameters": {"status": "todo"},
            }
        )
        self.assertEqual(response["statusCode"], 200)
        body = self.parse_body(response)
        self.assertEqual([task["taskId"] for task in body["tasks"]], ["task-2"])

    def test_get_task_returns_404_for_other_users(self):
        self.tasks_table.put_item(
            Item={
                "task_id": "task-1",
                "user_id": "internal-user-2",
                "title": "Secret task",
                "description": "",
                "status": "todo",
                "due_date": "",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )

        response = self.invoke(
            {
                "resource": "/tasks/{taskId}",
                "httpMethod": "GET",
                "headers": self.auth_headers(),
                "pathParameters": {"taskId": "task-1"},
            }
        )
        self.assertEqual(response["statusCode"], 404)

    def test_update_task_partially_updates_owned_task(self):
        self.tasks_table.put_item(
            Item={
                "task_id": "task-1",
                "user_id": "internal-user-1",
                "title": "Old title",
                "description": "Old description",
                "status": "todo",
                "due_date": "",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )

        response = self.invoke(
            {
                "resource": "/tasks/{taskId}",
                "httpMethod": "PUT",
                "headers": self.auth_headers(),
                "pathParameters": {"taskId": "task-1"},
                "body": json.dumps({"status": "in_progress", "description": "New description"}),
            }
        )

        self.assertEqual(response["statusCode"], 200)
        body = self.parse_body(response)
        self.assertEqual(body["title"], "Old title")
        self.assertEqual(body["status"], "in_progress")
        self.assertEqual(body["description"], "New description")

    def test_delete_task_returns_204_and_404_when_not_owned(self):
        self.tasks_table.put_item(
            Item={
                "task_id": "task-1",
                "user_id": "internal-user-1",
                "title": "Task",
                "description": "",
                "status": "todo",
                "due_date": "",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )
        self.tasks_table.put_item(
            Item={
                "task_id": "task-2",
                "user_id": "internal-user-2",
                "title": "Other Task",
                "description": "",
                "status": "todo",
                "due_date": "",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )

        deleted = self.invoke(
            {
                "resource": "/tasks/{taskId}",
                "httpMethod": "DELETE",
                "headers": self.auth_headers(),
                "pathParameters": {"taskId": "task-1"},
            }
        )
        self.assertEqual(deleted["statusCode"], 204)

        missing = self.invoke(
            {
                "resource": "/tasks/{taskId}",
                "httpMethod": "DELETE",
                "headers": self.auth_headers(),
                "pathParameters": {"taskId": "task-2"},
            }
        )
        self.assertEqual(missing["statusCode"], 404)

    def test_invalid_json_and_invalid_status_return_400(self):
        invalid_json = self.invoke(
            {
                "resource": "/tasks",
                "httpMethod": "POST",
                "headers": self.auth_headers(),
                "body": "{invalid",
            }
        )
        self.assertEqual(invalid_json["statusCode"], 400)

        invalid_status = self.invoke(
            {
                "resource": "/tasks",
                "httpMethod": "POST",
                "headers": self.auth_headers(),
                "body": json.dumps({"title": "Task", "status": "blocked"}),
            }
        )
        self.assertEqual(invalid_status["statusCode"], 400)


if __name__ == "__main__":
    unittest.main()
