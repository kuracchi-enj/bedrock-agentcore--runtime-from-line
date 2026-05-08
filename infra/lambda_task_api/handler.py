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
from life_os_shared.identity import resolve_internal_user_id_from_line_headers
from life_os_shared.tasks import deserialize_item, list_tasks_for_user, task_to_response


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


def create_task(event: dict) -> dict:
    payload = parse_json_body(event)
    user_id = resolve_internal_user_id_from_line_headers(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )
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
    user_id = resolve_internal_user_id_from_line_headers(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )
    status_filter = get_query_param(event, "status")
    if status_filter is not None:
        normalize_status(status_filter, required=False)
    items = list_tasks_for_user(
        table=table(),
        index_name=user_created_at_index_name(),
        user_id=user_id,
        status_filter=status_filter,
    )
    return response(200, {"tasks": items})


def get_task(event: dict, task_id: str) -> dict:
    user_id = resolve_internal_user_id_from_line_headers(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )
    result = table().get_item(Key={"task_id": task_id})
    item = deserialize_item(result.get("Item"))
    if item is None or item["user_id"] != user_id:
        return error_response(404, "task not found")
    return response(200, task_to_response(item))


def update_task(event: dict, task_id: str) -> dict:
    user_id = resolve_internal_user_id_from_line_headers(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )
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
    user_id = resolve_internal_user_id_from_line_headers(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )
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
