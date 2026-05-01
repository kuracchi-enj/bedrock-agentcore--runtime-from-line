import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace


MODULE_PATH = Path(__file__).resolve().parents[1] / "infra" / "lambda_finance_api" / "handler.py"


class FakeKeyCondition:
    def __init__(self, attribute_name, value):
        self.attribute_name = attribute_name
        self.value = value


class FakeKeyBuilder:
    def __init__(self, attribute_name):
        self.attribute_name = attribute_name

    def eq(self, value):
        return FakeKeyCondition(self.attribute_name, value)


class FakeFinanceTable:
    def __init__(self):
        self.items = {}

    def put_item(self, Item):
        self.items[Item["entry_id"]] = dict(Item)

    def get_item(self, Key):
        item = self.items.get(Key["entry_id"])
        if item is None:
            return {}
        return {"Item": dict(item)}

    def query(self, IndexName, KeyConditionExpression, ScanIndexForward):
        items = [
            dict(item)
            for item in self.items.values()
            if item.get(KeyConditionExpression.attribute_name) == KeyConditionExpression.value
        ]
        items.sort(key=lambda item: item["transaction_at"], reverse=not ScanIndexForward)
        return {"Items": items}

    def delete_item(self, Key, ConditionExpression=None):
        entry_id = Key["entry_id"]
        if entry_id not in self.items:
            raise FakeClientError("ConditionalCheckFailedException")
        del self.items[entry_id]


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


class FakeClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FinanceApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("finance_api_handler", MODULE_PATH)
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
        os.environ["FINANCE_TABLE_NAME"] = "finance-entries"
        os.environ["FINANCE_USER_TRANSACTION_AT_INDEX_NAME"] = "user_id-transaction_at-index"
        os.environ["USERS_TABLE_NAME"] = "users"
        os.environ["USER_IDENTITY_LINKS_TABLE_NAME"] = "user-identity-links"

        self.finance_table = FakeFinanceTable()
        self.users_table = FakeLookupTable("user_id")
        self.identity_links_table = FakeLookupTable("provider_identity_key")
        self.handler.table = lambda: self.finance_table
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
        self.users_table.put_item(
            Item={
                "user_id": "internal-user-2",
                "display_name": "Other",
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

        timestamps = iter(
            [
                "2026-05-01T00:00:00+00:00",
                "2026-05-01T00:00:00+00:00",
                "2026-05-01T01:00:00+00:00",
                "2026-05-01T02:00:00+00:00",
            ]
        )
        entry_ids = iter(["entry-1", "entry-2"])
        self.handler.utc_now_iso = lambda: next(timestamps)
        self.handler.uuid.uuid4 = lambda: next(entry_ids)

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

    def test_create_finance_entry_resolves_user_and_defaults_currency(self):
        response = self.invoke(
            {
                "resource": "/finance-entries",
                "httpMethod": "POST",
                "headers": self.auth_headers(),
                "body": json.dumps(
                    {
                        "entryType": "expense",
                        "amount": 1200,
                        "category": "食費",
                        "transactionAt": "2026-05-01T09:00:00+09:00",
                    }
                ),
            }
        )

        self.assertEqual(response["statusCode"], 201)
        body = self.parse_body(response)
        self.assertEqual(body["entryId"], "entry-1")
        self.assertEqual(body["currency"], "JPY")
        self.assertEqual(self.finance_table.items["entry-1"]["user_id"], "internal-user-1")

    def test_list_finance_entries_filters_by_type_category_and_date(self):
        self.finance_table.put_item(
            Item={
                "entry_id": "entry-1",
                "user_id": "internal-user-1",
                "entry_type": "expense",
                "amount": 1200,
                "currency": "JPY",
                "counterparty": "コンビニ",
                "category": "食費",
                "note": "",
                "transaction_at": "2026-05-02T08:00:00+09:00",
                "created_at": "2026-05-02T00:00:00+00:00",
                "updated_at": "2026-05-02T00:00:00+00:00",
            }
        )
        self.finance_table.put_item(
            Item={
                "entry_id": "entry-2",
                "user_id": "internal-user-1",
                "entry_type": "income",
                "amount": 5000,
                "currency": "JPY",
                "counterparty": "会社",
                "category": "給与",
                "note": "",
                "transaction_at": "2026-05-01T08:00:00+09:00",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )

        response = self.invoke(
            {
                "resource": "/finance-entries",
                "httpMethod": "GET",
                "headers": self.auth_headers(),
                "queryStringParameters": {
                    "entryType": "expense",
                    "category": "食費",
                    "from": "2026-05-02T00:00:00+09:00",
                    "to": "2026-05-02T23:59:59+09:00",
                },
            }
        )
        self.assertEqual(response["statusCode"], 200)
        body = self.parse_body(response)
        self.assertEqual([item["entryId"] for item in body["financeEntries"]], ["entry-1"])

    def test_get_finance_entry_returns_404_for_other_users(self):
        self.finance_table.put_item(
            Item={
                "entry_id": "entry-1",
                "user_id": "internal-user-2",
                "entry_type": "expense",
                "amount": 500,
                "currency": "JPY",
                "counterparty": "Store",
                "category": "雑費",
                "note": "",
                "transaction_at": "2026-05-01T08:00:00+09:00",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )
        response = self.invoke(
            {
                "resource": "/finance-entries/{entryId}",
                "httpMethod": "GET",
                "headers": self.auth_headers(),
                "pathParameters": {"entryId": "entry-1"},
            }
        )
        self.assertEqual(response["statusCode"], 404)

    def test_update_finance_entry_partially_updates_owned_entry(self):
        self.finance_table.put_item(
            Item={
                "entry_id": "entry-1",
                "user_id": "internal-user-1",
                "entry_type": "expense",
                "amount": 500,
                "currency": "JPY",
                "counterparty": "Store",
                "category": "雑費",
                "note": "",
                "transaction_at": "2026-05-01T08:00:00+09:00",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )
        response = self.invoke(
            {
                "resource": "/finance-entries/{entryId}",
                "httpMethod": "PUT",
                "headers": self.auth_headers(),
                "pathParameters": {"entryId": "entry-1"},
                "body": json.dumps({"amount": 900, "note": "ランチ"}),
            }
        )
        self.assertEqual(response["statusCode"], 200)
        body = self.parse_body(response)
        self.assertEqual(body["amount"], 900)
        self.assertEqual(body["note"], "ランチ")

    def test_delete_finance_entry_returns_204_and_404_when_not_owned(self):
        self.finance_table.put_item(
            Item={
                "entry_id": "entry-1",
                "user_id": "internal-user-1",
                "entry_type": "expense",
                "amount": 500,
                "currency": "JPY",
                "counterparty": "Store",
                "category": "雑費",
                "note": "",
                "transaction_at": "2026-05-01T08:00:00+09:00",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )
        self.finance_table.put_item(
            Item={
                "entry_id": "entry-2",
                "user_id": "internal-user-2",
                "entry_type": "income",
                "amount": 1000,
                "currency": "JPY",
                "counterparty": "会社",
                "category": "給与",
                "note": "",
                "transaction_at": "2026-05-01T08:00:00+09:00",
                "created_at": "2026-05-01T00:00:00+00:00",
                "updated_at": "2026-05-01T00:00:00+00:00",
            }
        )

        deleted = self.invoke(
            {
                "resource": "/finance-entries/{entryId}",
                "httpMethod": "DELETE",
                "headers": self.auth_headers(),
                "pathParameters": {"entryId": "entry-1"},
            }
        )
        self.assertEqual(deleted["statusCode"], 204)

        missing = self.invoke(
            {
                "resource": "/finance-entries/{entryId}",
                "httpMethod": "DELETE",
                "headers": self.auth_headers(),
                "pathParameters": {"entryId": "entry-2"},
            }
        )
        self.assertEqual(missing["statusCode"], 404)

    def test_invalid_amount_and_missing_identity_return_errors(self):
        invalid_amount = self.invoke(
            {
                "resource": "/finance-entries",
                "httpMethod": "POST",
                "headers": self.auth_headers(),
                "body": json.dumps(
                    {
                        "entryType": "expense",
                        "amount": -1,
                        "category": "食費",
                        "transactionAt": "2026-05-01T09:00:00+09:00",
                    }
                ),
            }
        )
        self.assertEqual(invalid_amount["statusCode"], 400)

        missing_identity = self.invoke(
            {
                "resource": "/finance-entries",
                "httpMethod": "GET",
            }
        )
        self.assertEqual(missing_identity["statusCode"], 401)


if __name__ == "__main__":
    unittest.main()
