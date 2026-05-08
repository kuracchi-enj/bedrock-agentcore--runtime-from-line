import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "infra" / "lambda_schedule_api" / "handler.py"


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


class FakeSecretsManager:
    def __init__(self, values):
        self.values = values

    def get_secret_value(self, SecretId):
        return {"SecretString": self.values[SecretId]}


class FakeUrlResponse:
    def __init__(self, *, status=200, body="", headers=None):
        self.status = status
        self._body = body.encode("utf-8")
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return self._body


class ScheduleApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("schedule_api_handler", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)

        fake_boto3 = ModuleType("boto3")
        fake_boto3.resource = lambda *args, **kwargs: None
        fake_boto3.client = lambda *args, **kwargs: None

        original_modules = {
            "boto3": sys.modules.get("boto3"),
        }
        sys.modules["boto3"] = fake_boto3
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
        os.environ["USERS_TABLE_NAME"] = "users"
        os.environ["USER_IDENTITY_LINKS_TABLE_NAME"] = "user-identity-links"
        os.environ["GOOGLE_CLIENT_ID"] = "149215056848-nt9j55glaeir1852p48em6pka628dhd5.apps.googleusercontent.com"
        os.environ["GOOGLE_CLIENT_SECRET_SECRET_NAME"] = "google-calendar/client-secret"
        os.environ["GOOGLE_REFRESH_TOKEN_SECRET_NAME"] = "google-calendar/refresh-token"
        os.environ["GOOGLE_CALENDAR_ID"] = "primary"
        os.environ["GOOGLE_TOKEN_URL"] = "https://oauth2.googleapis.com/token"
        os.environ["GOOGLE_CALENDAR_API_BASE_URL"] = "https://www.googleapis.com/calendar/v3"
        os.environ["SCHEDULE_DEFAULT_TIMEZONE"] = "Asia/Tokyo"

        self.users_table = FakeLookupTable("user_id")
        self.identity_links_table = FakeLookupTable("provider_identity_key")
        self.handler.users_table = lambda: self.users_table
        self.handler.user_identity_links_table = lambda: self.identity_links_table
        self.handler._secret_cache.clear()
        self.handler.secretsmanager = FakeSecretsManager(
            {
                "google-calendar/client-secret": json.dumps({"client_secret": "placeholder-secret"}),
                "google-calendar/refresh-token": json.dumps({"refresh_token": "refresh-token-value"}),
            }
        )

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
        self.handler.utc_now_iso = lambda: "2026-05-01T00:00:00+00:00"

    def auth_headers(self):
        return {
            "X-Provider-Type": "line",
            "X-Provider-User-Id": "U123",
        }

    def invoke(self, event):
        return self.handler.main(event, SimpleNamespace(aws_request_id="ctx-1"))

    def parse_body(self, response):
        if not response["body"]:
            return None
        return json.loads(response["body"])

    def test_create_schedule_event_creates_google_event_with_private_properties(self):
        requests_seen = []

        def fake_urlopen(req, timeout):
            requests_seen.append(req)
            if req.full_url == "https://oauth2.googleapis.com/token":
                return FakeUrlResponse(body=json.dumps({"access_token": "access-token"}))

            body = json.loads(req.data.decode("utf-8"))
            self.assertEqual(req.full_url, "https://www.googleapis.com/calendar/v3/calendars/primary/events?sendUpdates=none")
            self.assertEqual(body["summary"], "給料日")
            self.assertEqual(body["start"], {"date": "2026-05-25"})
            self.assertEqual(body["end"], {"date": "2026-05-26"})
            self.assertEqual(body["extendedProperties"]["private"]["lifeOsManaged"], "true")
            self.assertEqual(body["extendedProperties"]["private"]["lifeOsScheduleType"], "salary")
            return FakeUrlResponse(
                body=json.dumps(
                    {
                        "id": "event-1",
                        "summary": "給料日",
                        "description": "",
                        "location": "",
                        "created": "2026-05-01T00:00:00.000Z",
                        "updated": "2026-05-01T00:00:00.000Z",
                        "start": {"date": "2026-05-25"},
                        "end": {"date": "2026-05-26"},
                        "extendedProperties": {
                            "private": {
                                "lifeOsManaged": "true",
                                "lifeOsScheduleType": "salary",
                            }
                        },
                    }
                )
            )

        with patch.object(self.handler.request, "urlopen", side_effect=fake_urlopen):
            response = self.invoke(
                {
                    "resource": "/schedule-events",
                    "httpMethod": "POST",
                    "headers": self.auth_headers(),
                    "body": json.dumps(
                        {
                            "title": "給料日",
                            "startAt": "2026-05-25",
                            "allDay": True,
                            "scheduleType": "salary",
                        }
                    ),
                }
            )

        self.assertEqual(len(requests_seen), 2)
        self.assertEqual(response["statusCode"], 201)
        body = self.parse_body(response)
        self.assertEqual(body["eventId"], "event-1")
        self.assertTrue(body["allDay"])
        self.assertEqual(body["endAt"], "2026-05-25")

    def test_list_schedule_events_returns_managed_and_existing_events(self):
        urls = []

        def fake_urlopen(req, timeout):
            urls.append(req.full_url)
            if req.full_url == "https://oauth2.googleapis.com/token":
                return FakeUrlResponse(body=json.dumps({"access_token": "access-token"}))
            return FakeUrlResponse(
                body=json.dumps(
                    {
                        "items": [
                            {
                                "id": "event-1",
                                "summary": "カード支払日",
                                "created": "2026-05-01T00:00:00.000Z",
                                "updated": "2026-05-01T00:00:00.000Z",
                                "start": {"date": "2026-05-27"},
                                "end": {"date": "2026-05-28"},
                                "extendedProperties": {
                                    "private": {
                                        "lifeOsManaged": "true",
                                        "lifeOsScheduleType": "billing",
                                    }
                                },
                            },
                            {
                                "id": "event-2",
                                "summary": "既存会議",
                                "created": "2026-05-01T00:00:00.000Z",
                                "updated": "2026-05-01T00:00:00.000Z",
                                "start": {"dateTime": "2026-05-10T10:00:00+09:00"},
                                "end": {"dateTime": "2026-05-10T11:00:00+09:00"},
                            }
                        ]
                    }
                )
            )

        with patch.object(self.handler.request, "urlopen", side_effect=fake_urlopen):
            response = self.invoke(
                {
                    "resource": "/schedule-events",
                    "httpMethod": "GET",
                    "headers": self.auth_headers(),
                    "queryStringParameters": {
                        "from": "2026-05-01T00:00:00+09:00",
                        "to": "2026-05-31T23:59:59+09:00",
                        "scheduleType": "billing",
                        "q": "カード",
                    },
                }
            )

        self.assertEqual(response["statusCode"], 200)
        self.assertIn("privateExtendedProperty=lifeOsScheduleType%3Dbilling", urls[1])
        self.assertIn("singleEvents=true", urls[1])
        body = self.parse_body(response)
        self.assertEqual(body["scheduleEvents"][0]["scheduleType"], "billing")
        self.assertTrue(body["scheduleEvents"][0]["managedByLifeOs"])
        self.assertFalse(body["scheduleEvents"][1]["managedByLifeOs"])

    def test_update_schedule_event_patches_existing_unmanaged_event(self):
        seen_methods = []

        def fake_urlopen(req, timeout):
            seen_methods.append((req.method, req.full_url))
            if req.full_url == "https://oauth2.googleapis.com/token":
                return FakeUrlResponse(body=json.dumps({"access_token": "access-token"}))
            if req.method == "GET":
                return FakeUrlResponse(
                    body=json.dumps(
                        {
                            "id": "event-1",
                            "summary": "支払日",
                            "description": "",
                            "location": "",
                            "created": "2026-05-01T00:00:00.000Z",
                            "updated": "2026-05-01T00:00:00.000Z",
                            "start": {"date": "2026-05-27"},
                            "end": {"date": "2026-05-28"},
                            "extendedProperties": {
                                "private": {
                                    "existingKey": "keep-me",
                                }
                            },
                        }
                    )
                )
            body = json.loads(req.data.decode("utf-8"))
            self.assertEqual(req.method, "PATCH")
            self.assertEqual(body["summary"], "カード支払日")
            self.assertEqual(body["extendedProperties"]["private"]["lifeOsScheduleType"], "general")
            self.assertEqual(body["extendedProperties"]["private"]["existingKey"], "keep-me")
            self.assertNotIn("lifeOsManaged", body["extendedProperties"]["private"])
            return FakeUrlResponse(
                body=json.dumps(
                    {
                        "id": "event-1",
                        "summary": "カード支払日",
                        "description": "",
                        "location": "",
                        "created": "2026-05-01T00:00:00.000Z",
                        "updated": "2026-05-01T01:00:00.000Z",
                        "start": {"date": "2026-05-27"},
                        "end": {"date": "2026-05-28"},
                        "extendedProperties": {
                            "private": {
                                "existingKey": "keep-me",
                                "lifeOsScheduleType": "general",
                            }
                        },
                    }
                )
            )

        with patch.object(self.handler.request, "urlopen", side_effect=fake_urlopen):
            response = self.invoke(
                {
                    "resource": "/schedule-events/{eventId}",
                    "httpMethod": "PUT",
                    "headers": self.auth_headers(),
                    "pathParameters": {"eventId": "event-1"},
                    "body": json.dumps({"title": "カード支払日"}),
                }
            )

        self.assertEqual(response["statusCode"], 200)
        body = self.parse_body(response)
        self.assertEqual(body["title"], "カード支払日")
        self.assertFalse(body["managedByLifeOs"])
        self.assertEqual(seen_methods[1][0], "GET")
        self.assertEqual(seen_methods[3][0], "PATCH")

    def test_delete_schedule_event_allows_existing_event(self):
        def fake_urlopen(req, timeout):
            if req.full_url == "https://oauth2.googleapis.com/token":
                return FakeUrlResponse(body=json.dumps({"access_token": "access-token"}))
            if req.method == "GET":
                return FakeUrlResponse(
                    body=json.dumps(
                        {
                            "id": "event-1",
                            "summary": "Existing event",
                            "start": {"date": "2026-05-01"},
                            "end": {"date": "2026-05-02"},
                            "extendedProperties": {"private": {}},
                        }
                    )
                )
            if req.method == "DELETE":
                return FakeUrlResponse(body="")
            raise AssertionError(f"unexpected method: {req.method}")

        with patch.object(self.handler.request, "urlopen", side_effect=fake_urlopen):
            response = self.invoke(
                {
                    "resource": "/schedule-events/{eventId}",
                    "httpMethod": "DELETE",
                    "headers": self.auth_headers(),
                    "pathParameters": {"eventId": "event-1"},
                }
            )

        self.assertEqual(response["statusCode"], 204)


if __name__ == "__main__":
    unittest.main()
