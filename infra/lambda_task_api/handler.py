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

VALID_STATUSES = {"todo", "in_progress", "done"}


def table():
    return dynamodb.Table(os.environ["TASK_TABLE_NAME"])


def users_table():
    return dynamodb.Table(os.environ["USERS_TABLE_NAME"])


def user_identity_links_table():
    return dynamodb.Table(os.environ["USER_IDENTITY_LINKS_TABLE_NAME"])


def user_created_at_index_name() -> str:
    return os.environ["TASKS_USER_CREATED_AT_INDEX_NAME"]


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


def normalize_status(value: object, *, required: bool, current_value: str | None = None) -> str:
    if value is None:
        if required:
            return "todo"
        return current_value or "todo"
    if not isinstance(value, str):
        raise ValueError("status must be a string")
    normalized = value.strip()
    if normalized not in VALID_STATUSES:
        raise ValueError("status must be one of todo, in_progress, done")
    return normalized


def normalize_due_date(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("dueDate must be a string")
    return value.strip()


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


def task_to_response(item: dict) -> dict:
    return {
        "taskId": item["task_id"],
        "title": item["title"],
        "description": item["description"],
        "status": item["status"],
        "dueDate": item["due_date"],
        "createdAt": item["created_at"],
        "updatedAt": item["updated_at"],
    }


def get_query_param(event: dict, key: str) -> str | None:
    params = event.get("queryStringParameters") or {}
    value = params.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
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
        Key={
            "provider_identity_key": build_provider_identity_key(provider_type, provider_user_id),
        }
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


def create_task(event: dict) -> dict:
    payload = parse_json_body(event)
    user_id = resolve_internal_user_id(event)
    title = require_non_empty_string(payload.get("title"), "title")
    description = normalize_optional_string(payload.get("description"), "description")
    status = normalize_status(payload.get("status"), required=True)
    due_date = normalize_due_date(payload.get("dueDate"))
    now = utc_now_iso()
    item = {
        "task_id": str(uuid.uuid4()),
        "user_id": user_id,
        "title": title,
        "description": description,
        "status": status,
        "due_date": due_date,
        "created_at": now,
        "updated_at": now,
    }
    table().put_item(Item=item)
    return response(201, task_to_response(item))


def list_tasks(event: dict) -> dict:
    user_id = resolve_internal_user_id(event)
    status_filter = get_query_param(event, "status")
    if status_filter is not None:
        normalize_status(status_filter, required=False)

    query_result = table().query(
        IndexName=user_created_at_index_name(),
        KeyConditionExpression=Key("user_id").eq(user_id),
        ScanIndexForward=False,
    )
    items = [task_to_response(deserialize_item(item)) for item in query_result.get("Items", [])]
    if status_filter is not None:
        items = [item for item in items if item["status"] == status_filter]
    return response(200, {"tasks": items})


def get_task(event: dict, task_id: str) -> dict:
    user_id = resolve_internal_user_id(event)
    result = table().get_item(Key={"task_id": task_id})
    item = deserialize_item(result.get("Item"))
    if item is None or item["user_id"] != user_id:
        return error_response(404, "task not found")
    return response(200, task_to_response(item))


def update_task(event: dict, task_id: str) -> dict:
    user_id = resolve_internal_user_id(event)
    payload = parse_json_body(event)
    existing = table().get_item(Key={"task_id": task_id}).get("Item")
    current_item = deserialize_item(existing)
    if current_item is None or current_item["user_id"] != user_id:
        return error_response(404, "task not found")

    updated_title = current_item["title"]
    updated_description = current_item["description"]
    updated_status = current_item["status"]
    updated_due_date = current_item["due_date"]

    if "title" in payload:
        updated_title = require_non_empty_string(payload.get("title"), "title")
    if "description" in payload:
        updated_description = normalize_optional_string(payload.get("description"), "description")
    if "status" in payload:
        updated_status = normalize_status(payload.get("status"), required=False, current_value=current_item["status"])
    if "dueDate" in payload:
        updated_due_date = normalize_due_date(payload.get("dueDate"))

    now = utc_now_iso()
    item = {
        **current_item,
        "title": updated_title,
        "description": updated_description,
        "status": updated_status,
        "due_date": updated_due_date,
        "updated_at": now,
    }
    table().put_item(Item=item)
    return response(200, task_to_response(item))


def delete_task_for_user(event: dict, task_id: str) -> dict:
    user_id = resolve_internal_user_id(event)
    existing = table().get_item(Key={"task_id": task_id}).get("Item")
    current_item = deserialize_item(existing)
    if current_item is None or current_item["user_id"] != user_id:
        return error_response(404, "task not found")
    try:
        table().delete_item(
            Key={"task_id": task_id},
            ConditionExpression="attribute_exists(task_id)",
        )
    except ClientError as exc:
        error_code = exc.response.get("Error", {}).get("Code")
        if error_code == "ConditionalCheckFailedException":
            return error_response(404, "task not found")
        raise
    return response(204)


def route(event: dict) -> dict:
    http_method = event.get("httpMethod", "")
    resource = event.get("resource", "")
    path_parameters = event.get("pathParameters") or {}
    task_id = path_parameters.get("taskId")

    if resource == "/tasks" and http_method == "POST":
        return create_task(event)
    if resource == "/tasks" and http_method == "GET":
        return list_tasks(event)
    if resource == "/tasks/{taskId}" and http_method == "GET" and task_id:
        return get_task(event, task_id)
    if resource == "/tasks/{taskId}" and http_method == "PUT" and task_id:
        return update_task(event, task_id)
    if resource == "/tasks/{taskId}" and http_method == "DELETE" and task_id:
        return delete_task_for_user(event, task_id)
    return error_response(404, "route not found")


def main(event, context):
    try:
        return route(event)
    except ValueError as exc:
        logger.info("Task API validation error: %s", exc)
        return error_response(400, str(exc))
    except PermissionError as exc:
        logger.info("Task API permission error: %s", exc)
        return error_response(401, str(exc))
    except Exception:
        logger.exception("Task API request failed")
        return error_response(500, "internal server error")
