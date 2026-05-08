import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace


MODULE_PATH = Path(__file__).resolve().parents[1] / "infra" / "lambda_dashboard_api" / "handler.py"


class FakeKeyCondition:
    def __init__(self, attribute_name, value):
        self.attribute_name = attribute_name
        self.value = value


class FakeKeyBuilder:
    def __init__(self, attribute_name):
        self.attribute_name = attribute_name

    def eq(self, value):
        return FakeKeyCondition(self.attribute_name, value)


class FakeLookupTable:
    def __init__(self, key_name):
        self.key_name = key_name
        self.items = {}

    def put_item(self, Item):
        self.items[Item[self.key_name]] = dict(Item)

    def get_item(self, Key):
        item = self.items.get(Key[self.key_name])
        if item is None:
            return {}
        return {"Item": dict(item)}


class FakeTaskTable:
    def __init__(self):
        self.items = {}

    def put_item(self, Item):
        self.items[Item["task_id"]] = dict(Item)

    def query(self, IndexName, KeyConditionExpression, ScanIndexForward):
        items = [
            dict(item)
            for item in self.items.values()
            if item.get(KeyConditionExpression.attribute_name) == KeyConditionExpression.value
        ]
        items.sort(key=lambda item: item["created_at"], reverse=not ScanIndexForward)
        return {"Items": items}


class FakeFinanceTable:
    def __init__(self):
        self.items = {}

    def put_item(self, Item):
        self.items[Item["entry_id"]] = dict(Item)

    def query(self, IndexName, KeyConditionExpression, ScanIndexForward):
        items = [
            dict(item)
            for item in self.items.values()
            if item.get(KeyConditionExpression.attribute_name) == KeyConditionExpression.value
        ]
        items.sort(key=lambda item: item["transaction_at"], reverse=not ScanIndexForward)
        return {"Items": items}


class FakeSecretsManager:
    def get_secret_value(self, SecretId):
        raise AssertionError("secrets manager should not be called in this test")


class DashboardApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("dashboard_api_handler", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)

        fake_boto3 = ModuleType("boto3")
        fake_boto3.resource = lambda *args, **kwargs: None
        fake_boto3.client = lambda *args, **kwargs: None

        fake_conditions = ModuleType("boto3.dynamodb.conditions")
        fake_conditions.Key = FakeKeyBuilder

        originals = {
            "boto3": sys.modules.get("boto3"),
            "boto3.dynamodb": sys.modules.get("boto3.dynamodb"),
            "boto3.dynamodb.conditions": sys.modules.get("boto3.dynamodb.conditions"),
        }
        sys.modules["boto3"] = fake_boto3
        sys.modules["boto3.dynamodb"] = ModuleType("boto3.dynamodb")
        sys.modules["boto3.dynamodb.conditions"] = fake_conditions
        try:
            spec.loader.exec_module(module)
        finally:
            for name, original in originals.items():
                if original is None:
                    del sys.modules[name]
                else:
                    sys.modules[name] = original
        cls.handler = module

    def setUp(self):
        os.environ["TASK_TABLE_NAME"] = "tasks"
        os.environ["TASKS_USER_CREATED_AT_INDEX_NAME"] = "user_id-created_at-index"
        os.environ["FINANCE_TABLE_NAME"] = "finance-entries"
        os.environ["FINANCE_USER_TRANSACTION_AT_INDEX_NAME"] = "user_id-transaction_at-index"
        os.environ["USERS_TABLE_NAME"] = "users"
        os.environ["USER_IDENTITY_LINKS_TABLE_NAME"] = "user-identity-links"
        os.environ["GOOGLE_CLIENT_ID"] = "client-id"
        os.environ["GOOGLE_CLIENT_SECRET_SECRET_NAME"] = "client-secret"
        os.environ["GOOGLE_REFRESH_TOKEN_SECRET_NAME"] = "refresh-token"
        os.environ["GOOGLE_CALENDAR_ID"] = "primary"
        os.environ["GOOGLE_TOKEN_URL"] = "https://oauth2.googleapis.com/token"
        os.environ["GOOGLE_CALENDAR_API_BASE_URL"] = "https://www.googleapis.com/calendar/v3"
        os.environ["DASHBOARD_DEFAULT_INTERNAL_USER_ID"] = "life-os-user-admin-001"

        self.tasks_table = FakeTaskTable()
        self.finance_table = FakeFinanceTable()
        self.users_table = FakeLookupTable("user_id")
        self.identity_links_table = FakeLookupTable("provider_identity_key")
        self.handler.task_table = lambda: self.tasks_table
        self.handler.finance_table = lambda: self.finance_table
        self.handler.users_table = lambda: self.users_table
        self.handler.user_identity_links_table = lambda: self.identity_links_table
        self.handler.secretsmanager = FakeSecretsManager()
        self.handler._secret_cache.clear()
        self.handler.utc_now_iso = lambda: "2026-05-07T00:00:00+00:00"

        self.users_table.put_item(
            Item={
                "user_id": "life-os-user-admin-001",
                "display_name": "kuracchi",
                "status": "active",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )
        self.identity_links_table.put_item(
            Item={
                "provider_identity_key": "COGNITO#sub-123",
                "provider": "cognito",
                "provider_user_id": "sub-123",
                "user_id": "life-os-user-admin-001",
                "created_at": "2026-05-01T00:00:00+00:00",
            }
        )

    def invoke(self, event):
        return self.handler.main(event, SimpleNamespace(aws_request_id="ctx-1"))

    def parse_body(self, response):
        if not response["body"]:
            return None
        return json.loads(response["body"])

    def cognito_event(self, resource, method="GET", query=None, sub="sub-123"):
        return {
            "resource": resource,
            "httpMethod": method,
            "queryStringParameters": query or {},
            "requestContext": {
                "authorizer": {
                    "claims": {
                        "sub": sub,
                        "email": "kuracchi@example.com",
                    }
                }
            },
        }

    def test_bootstrap_link_creates_identity_link_for_first_login(self):
        response = self.invoke(self.cognito_event("/dashboard/bootstrap-link", method="POST", sub="sub-new"))

        self.assertEqual(response["statusCode"], 201)
        body = self.parse_body(response)
        self.assertTrue(body["linked"])
        self.assertEqual(
            self.identity_links_table.items["COGNITO#sub-new"]["user_id"],
            "life-os-user-admin-001",
        )

    def test_dashboard_tasks_reads_tasks_for_cognito_user(self):
        self.tasks_table.put_item(
            Item={
                "task_id": "task-1",
                "user_id": "life-os-user-admin-001",
                "title": "Buy milk",
                "description": "",
                "status": "todo",
                "due_date": "",
                "created_at": "2026-05-02T00:00:00+00:00",
                "updated_at": "2026-05-02T00:00:00+00:00",
            }
        )
        self.tasks_table.put_item(
            Item={
                "task_id": "task-2",
                "user_id": "other-user",
                "title": "Other task",
                "description": "",
                "status": "todo",
                "due_date": "",
                "created_at": "2026-05-03T00:00:00+00:00",
                "updated_at": "2026-05-03T00:00:00+00:00",
            }
        )

        response = self.invoke(
            self.cognito_event("/dashboard/tasks", query={"status": "todo"})
        )

        self.assertEqual(response["statusCode"], 200)
        body = self.parse_body(response)
        self.assertEqual(len(body["tasks"]), 1)
        self.assertEqual(body["tasks"][0]["title"], "Buy milk")

    def test_dashboard_summary_combines_task_finance_and_schedule(self):
        self.tasks_table.put_item(
            Item={
                "task_id": "task-1",
                "user_id": "life-os-user-admin-001",
                "title": "Task 1",
                "description": "",
                "status": "todo",
                "due_date": "",
                "created_at": "2026-05-02T00:00:00+00:00",
                "updated_at": "2026-05-02T00:00:00+00:00",
            }
        )
        self.finance_table.put_item(
            Item={
                "entry_id": "entry-1",
                "user_id": "life-os-user-admin-001",
                "entry_type": "expense",
                "amount": 750,
                "currency": "JPY",
                "counterparty": "マクドナルド",
                "category": "外食",
                "note": "",
                "transaction_at": "2026-05-01T12:00:00+09:00",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )
        self.handler.google_access_token = lambda: "access-token"
        self.handler.list_schedule_events_for_user = lambda **kwargs: [
            {
                "eventId": "event-1",
                "title": "会議",
                "description": "",
                "startAt": "2026-05-08T10:00:00+09:00",
                "endAt": "2026-05-08T11:00:00+09:00",
                "allDay": False,
                "location": "",
                "scheduleType": "general",
                "managedByLifeOs": False,
                "createdAt": "2026-05-01T00:00:00.000Z",
                "updatedAt": "2026-05-01T00:00:00.000Z",
            }
        ]

        response = self.invoke(self.cognito_event("/dashboard/summary"))

        self.assertEqual(response["statusCode"], 200)
        body = self.parse_body(response)
        self.assertEqual(body["taskCount"], 1)
        self.assertEqual(body["openTaskCount"], 1)
        self.assertEqual(body["financeEntryCount"], 1)
        self.assertEqual(body["upcomingScheduleCount"], 1)


if __name__ == "__main__":
    unittest.main()
