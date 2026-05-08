from __future__ import annotations

import json
import logging
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

_shared_python_dir = Path(__file__).resolve().parents[1] / "lambda_shared" / "python"
if _shared_python_dir.exists() and str(_shared_python_dir) not in sys.path:
    sys.path.append(str(_shared_python_dir))

from life_os_shared.common import error_response, get_query_param, parse_json_body, response
from life_os_shared.finance import deserialize_item, finance_entry_to_response, list_finance_entries_for_user
from life_os_shared.identity import resolve_internal_user_id_from_line_headers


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


def create_finance_entry(event: dict) -> dict:
    payload = parse_json_body(event)
    user_id = resolve_internal_user_id_from_line_headers(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )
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
    user_id = resolve_internal_user_id_from_line_headers(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )
    entry_type_filter = get_query_param(event, "entryType")
    category_filter = get_query_param(event, "category")
    from_filter = get_query_param(event, "from")
    to_filter = get_query_param(event, "to")

    if entry_type_filter is not None:
        normalize_entry_type(entry_type_filter)

    items = list_finance_entries_for_user(
        table=table(),
        index_name=user_transaction_at_index_name(),
        user_id=user_id,
        entry_type_filter=entry_type_filter,
        category_filter=category_filter,
        from_filter=from_filter,
        to_filter=to_filter,
    )
    return response(200, {"financeEntries": items})


def get_finance_entry(event: dict, entry_id: str) -> dict:
    user_id = resolve_internal_user_id_from_line_headers(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )
    result = table().get_item(Key={"entry_id": entry_id})
    item = deserialize_item(result.get("Item"))
    if item is None or item["user_id"] != user_id:
        return error_response(404, "finance entry not found")
    return response(200, finance_entry_to_response(item))


def update_finance_entry(event: dict, entry_id: str) -> dict:
    user_id = resolve_internal_user_id_from_line_headers(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )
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
    user_id = resolve_internal_user_id_from_line_headers(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )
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
