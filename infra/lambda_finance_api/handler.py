from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError


logger = logging.getLogger()
logger.setLevel(logging.INFO)
dynamodb = boto3.resource("dynamodb")

VALID_ENTRY_TYPES = {"income", "expense"}


def table():
    return dynamodb.Table(os.environ["FINANCE_TABLE_NAME"])


def users_table():
    return dynamodb.Table(os.environ["USERS_TABLE_NAME"])


def user_identity_links_table():
    return dynamodb.Table(os.environ["USER_IDENTITY_LINKS_TABLE_NAME"])


def user_transaction_at_index_name() -> str:
    return os.environ["FINANCE_USER_TRANSACTION_AT_INDEX_NAME"]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def response(status_code: int, body: dict | None = None) -> dict:
    payload = ""
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False)
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": payload,
    }


def error_response(status_code: int, message: str) -> dict:
    return response(status_code, {"message": message})


def parse_json_body(event: dict) -> dict:
    raw_body = event.get("body") or ""
    if not raw_body:
        return {}
    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise ValueError("request body must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")
    return payload


def deserialize_item(item: dict | None) -> dict | None:
    if item is None:
        return None
    return json.loads(json.dumps(item, default=_decimal_default))


def _decimal_default(value):
    if isinstance(value, Decimal):
        if value % 1 == 0:
            return int(value)
        return float(value)
    raise TypeError(f"unsupported type: {type(value)!r}")


def require_non_empty_string(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} is required")
    return value.strip()


def normalize_optional_string(value: object, field_name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    return value.strip()


def normalize_entry_type(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("entryType is required")
    normalized = value.strip()
    if normalized not in VALID_ENTRY_TYPES:
        raise ValueError("entryType must be one of income, expense")
    return normalized


def normalize_amount(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("amount must be a positive integer")
    if value <= 0:
        raise ValueError("amount must be a positive integer")
    return value


def normalize_currency(value: object) -> str:
    if value is None:
        return "JPY"
    if not isinstance(value, str) or not value.strip():
        raise ValueError("currency must be a string")
    return value.strip().upper()


def normalize_transaction_at(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("transactionAt is required")
    return value.strip()


def get_query_param(event: dict, key: str) -> str | None:
    params = event.get("queryStringParameters") or {}
    value = params.get(key)
    if value is None or not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed or None


def get_header(event: dict, key: str) -> str | None:
    headers = event.get("headers") or {}
    for actual_key, actual_value in headers.items():
        if isinstance(actual_key, str) and actual_key.lower() == key.lower():
            if isinstance(actual_value, str):
                trimmed = actual_value.strip()
                return trimmed or None
    return None


def normalize_provider(provider_type: str) -> str:
    normalized = provider_type.strip().lower()
    if normalized != "line":
        raise ValueError("provider type must be line")
    return normalized


def build_provider_identity_key(provider_type: str, provider_user_id: str) -> str:
    return f"{provider_type.upper()}#{provider_user_id}"


def resolve_internal_user_id(event: dict) -> str:
    provider_type_raw = get_header(event, "X-Provider-Type")
    provider_user_id = get_header(event, "X-Provider-User-Id")
    if not provider_type_raw or not provider_user_id:
        raise PermissionError("caller identity is required")

    provider_type = normalize_provider(provider_type_raw)
    link_result = user_identity_links_table().get_item(
        Key={"provider_identity_key": build_provider_identity_key(provider_type, provider_user_id)}
    )
    link_item = deserialize_item(link_result.get("Item"))
    if link_item is None:
        raise PermissionError("identity link not found")

    user_id = link_item["user_id"]
    user_result = users_table().get_item(Key={"user_id": user_id})
    user_item = deserialize_item(user_result.get("Item"))
    if user_item is None:
        raise PermissionError("user not found")
    if user_item.get("status") != "active":
        raise PermissionError("user is not active")
    return user_id


def finance_entry_to_response(item: dict) -> dict:
    return {
        "entryId": item["entry_id"],
        "entryType": item["entry_type"],
        "amount": item["amount"],
        "currency": item["currency"],
        "counterparty": item["counterparty"],
        "category": item["category"],
        "note": item["note"],
        "transactionAt": item["transaction_at"],
        "createdAt": item["created_at"],
        "updatedAt": item["updated_at"],
    }


def create_finance_entry(event: dict) -> dict:
    payload = parse_json_body(event)
    user_id = resolve_internal_user_id(event)
    now = utc_now_iso()
    item = {
        "entry_id": str(uuid.uuid4()),
        "user_id": user_id,
        "entry_type": normalize_entry_type(payload.get("entryType")),
        "amount": normalize_amount(payload.get("amount")),
        "currency": normalize_currency(payload.get("currency")),
        "counterparty": normalize_optional_string(payload.get("counterparty"), "counterparty"),
        "category": require_non_empty_string(payload.get("category"), "category"),
        "note": normalize_optional_string(payload.get("note"), "note"),
        "transaction_at": normalize_transaction_at(payload.get("transactionAt")),
        "created_at": now,
        "updated_at": now,
    }
    table().put_item(Item=item)
    return response(201, finance_entry_to_response(item))


def list_finance_entries(event: dict) -> dict:
    user_id = resolve_internal_user_id(event)
    entry_type_filter = get_query_param(event, "entryType")
    category_filter = get_query_param(event, "category")
    from_filter = get_query_param(event, "from")
    to_filter = get_query_param(event, "to")

    if entry_type_filter is not None:
        normalize_entry_type(entry_type_filter)

    query_result = table().query(
        IndexName=user_transaction_at_index_name(),
        KeyConditionExpression=Key("user_id").eq(user_id),
        ScanIndexForward=False,
    )
    items = [deserialize_item(item) for item in query_result.get("Items", [])]

    if entry_type_filter is not None:
        items = [item for item in items if item["entry_type"] == entry_type_filter]
    if category_filter is not None:
        items = [item for item in items if item["category"] == category_filter]
    if from_filter is not None:
        items = [item for item in items if item["transaction_at"] >= from_filter]
    if to_filter is not None:
        items = [item for item in items if item["transaction_at"] <= to_filter]

    return response(200, {"financeEntries": [finance_entry_to_response(item) for item in items]})


def get_finance_entry(event: dict, entry_id: str) -> dict:
    user_id = resolve_internal_user_id(event)
    result = table().get_item(Key={"entry_id": entry_id})
    item = deserialize_item(result.get("Item"))
    if item is None or item["user_id"] != user_id:
        return error_response(404, "finance entry not found")
    return response(200, finance_entry_to_response(item))


def update_finance_entry(event: dict, entry_id: str) -> dict:
    user_id = resolve_internal_user_id(event)
    payload = parse_json_body(event)
    existing = table().get_item(Key={"entry_id": entry_id}).get("Item")
    current_item = deserialize_item(existing)
    if current_item is None or current_item["user_id"] != user_id:
        return error_response(404, "finance entry not found")

    updated_item = dict(current_item)
    if "entryType" in payload:
        updated_item["entry_type"] = normalize_entry_type(payload.get("entryType"))
    if "amount" in payload:
        updated_item["amount"] = normalize_amount(payload.get("amount"))
    if "currency" in payload:
        updated_item["currency"] = normalize_currency(payload.get("currency"))
    if "counterparty" in payload:
        updated_item["counterparty"] = normalize_optional_string(payload.get("counterparty"), "counterparty")
    if "category" in payload:
        updated_item["category"] = require_non_empty_string(payload.get("category"), "category")
    if "note" in payload:
        updated_item["note"] = normalize_optional_string(payload.get("note"), "note")
    if "transactionAt" in payload:
        updated_item["transaction_at"] = normalize_transaction_at(payload.get("transactionAt"))

    updated_item["updated_at"] = utc_now_iso()
    table().put_item(Item=updated_item)
    return response(200, finance_entry_to_response(updated_item))


def delete_finance_entry_for_user(event: dict, entry_id: str) -> dict:
    user_id = resolve_internal_user_id(event)
    existing = table().get_item(Key={"entry_id": entry_id}).get("Item")
    current_item = deserialize_item(existing)
    if current_item is None or current_item["user_id"] != user_id:
        return error_response(404, "finance entry not found")
    try:
        table().delete_item(
            Key={"entry_id": entry_id},
            ConditionExpression="attribute_exists(entry_id)",
        )
    except ClientError as exc:
        error_code = exc.response.get("Error", {}).get("Code")
        if error_code == "ConditionalCheckFailedException":
            return error_response(404, "finance entry not found")
        raise
    return response(204)


def route(event: dict) -> dict:
    http_method = event.get("httpMethod", "")
    resource = event.get("resource", "")
    path_parameters = event.get("pathParameters") or {}
    entry_id = path_parameters.get("entryId")

    if resource == "/finance-entries" and http_method == "POST":
        return create_finance_entry(event)
    if resource == "/finance-entries" and http_method == "GET":
        return list_finance_entries(event)
    if resource == "/finance-entries/{entryId}" and http_method == "GET" and entry_id:
        return get_finance_entry(event, entry_id)
    if resource == "/finance-entries/{entryId}" and http_method == "PUT" and entry_id:
        return update_finance_entry(event, entry_id)
    if resource == "/finance-entries/{entryId}" and http_method == "DELETE" and entry_id:
        return delete_finance_entry_for_user(event, entry_id)
    return error_response(404, "route not found")


def main(event, context):
    try:
        return route(event)
    except ValueError as exc:
        logger.info("Finance API validation error: %s", exc)
        return error_response(400, str(exc))
    except PermissionError as exc:
        logger.info("Finance API permission error: %s", exc)
        return error_response(401, str(exc))
    except Exception:
        logger.exception("Finance API request failed")
        return error_response(500, "internal server error")
