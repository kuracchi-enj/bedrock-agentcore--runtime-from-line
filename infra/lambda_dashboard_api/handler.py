from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

import boto3

_shared_python_dir = Path(__file__).resolve().parents[1] / "lambda_shared" / "python"
if _shared_python_dir.exists() and str(_shared_python_dir) not in sys.path:
    sys.path.append(str(_shared_python_dir))

from life_os_shared.common import get_query_param, response as response_base, utc_now_iso
from life_os_shared.finance import list_finance_entries_for_user
from life_os_shared.identity import get_cognito_claims, resolve_internal_user_id_from_cognito_claims
from life_os_shared.schedule import fetch_access_token, list_schedule_events_for_user
from life_os_shared.tasks import list_tasks_for_user


logger = logging.getLogger()
logger.setLevel(logging.INFO)
dynamodb = boto3.resource("dynamodb")
secretsmanager = boto3.client("secretsmanager")
_secret_cache: dict[str, str] = {}

VALID_TASK_STATUSES = {"todo", "in_progress", "done"}
VALID_FINANCE_ENTRY_TYPES = {"income", "expense"}
VALID_SCHEDULE_TYPES = {"general", "billing", "salary"}


def response(status_code: int, body: dict | None = None) -> dict:
    result = response_base(status_code, body)
    result["headers"]["Access-Control-Allow-Origin"] = os.environ.get("DASHBOARD_CORS_ALLOW_ORIGIN", "*")
    result["headers"]["Access-Control-Allow-Headers"] = "Content-Type,Authorization"
    result["headers"]["Access-Control-Allow-Methods"] = "GET,POST,OPTIONS"
    return result


def error_response(status_code: int, message: str) -> dict:
    return response(status_code, {"message": message})


def task_table():
    return dynamodb.Table(os.environ["TASK_TABLE_NAME"])


def finance_table():
    return dynamodb.Table(os.environ["FINANCE_TABLE_NAME"])


def users_table():
    return dynamodb.Table(os.environ["USERS_TABLE_NAME"])


def user_identity_links_table():
    return dynamodb.Table(os.environ["USER_IDENTITY_LINKS_TABLE_NAME"])


def tasks_user_created_at_index_name() -> str:
    return os.environ["TASKS_USER_CREATED_AT_INDEX_NAME"]


def finance_user_transaction_at_index_name() -> str:
    return os.environ["FINANCE_USER_TRANSACTION_AT_INDEX_NAME"]


def get_secret(secret_name_env: str) -> str:
    secret_name = os.environ[secret_name_env]
    cached = _secret_cache.get(secret_name)
    if cached is not None:
        return cached
    secret_value = secretsmanager.get_secret_value(SecretId=secret_name)["SecretString"]
    _secret_cache[secret_name] = secret_value
    return secret_value


def get_secret_value(secret_name_env: str, fallback_keys: tuple[str, ...]) -> str:
    raw_secret = get_secret(secret_name_env)
    try:
        payload = json.loads(raw_secret)
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict):
        for key in fallback_keys:
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return raw_secret.strip()


def default_internal_user_id() -> str:
    return os.environ["DASHBOARD_DEFAULT_INTERNAL_USER_ID"]


def google_access_token() -> str:
    return fetch_access_token(
        client_id=os.environ["GOOGLE_CLIENT_ID"].strip(),
        client_secret=get_secret_value("GOOGLE_CLIENT_SECRET_SECRET_NAME", ("client_secret", "value")),
        refresh_token=get_secret_value("GOOGLE_REFRESH_TOKEN_SECRET_NAME", ("refresh_token", "value")),
        token_url=os.environ["GOOGLE_TOKEN_URL"],
    )


def resolve_dashboard_user_id(event: dict) -> str:
    return resolve_internal_user_id_from_cognito_claims(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )


def normalize_task_status(value: str | None) -> str | None:
    if value is None:
        return None
    if value not in VALID_TASK_STATUSES:
        raise ValueError("status must be one of todo, in_progress, done")
    return value


def normalize_finance_entry_type(value: str | None) -> str | None:
    if value is None:
        return None
    if value not in VALID_FINANCE_ENTRY_TYPES:
        raise ValueError("entryType must be one of income, expense")
    return value


def normalize_schedule_type(value: str | None) -> str | None:
    if value is None:
        return None
    if value not in VALID_SCHEDULE_TYPES:
        raise ValueError("scheduleType must be one of general, billing, salary")
    return value


def bootstrap_link(event: dict) -> dict:
    claims = get_cognito_claims(event)
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        return error_response(401, "cognito sub claim is required")
    provider_identity_key = f"COGNITO#{sub.strip()}"

    link_table = user_identity_links_table()
    existing = link_table.get_item(Key={"provider_identity_key": provider_identity_key}).get("Item")
    if existing is not None:
        return response(
            200,
            {
                "linked": True,
                "userId": existing["user_id"],
                "providerIdentityKey": provider_identity_key,
            },
        )

    user_id = default_internal_user_id()
    user = users_table().get_item(Key={"user_id": user_id}).get("Item")
    if user is None:
        return error_response(404, "default internal user not found")
    if user.get("status") != "active":
        return error_response(403, "default internal user is not active")

    link_table.put_item(
        Item={
            "provider_identity_key": provider_identity_key,
            "provider": "cognito",
            "provider_user_id": sub.strip(),
            "user_id": user_id,
            "created_at": utc_now_iso(),
        }
    )
    return response(
        201,
        {
            "linked": True,
            "userId": user_id,
            "providerIdentityKey": provider_identity_key,
        },
    )


def list_dashboard_tasks(event: dict) -> dict:
    user_id = resolve_dashboard_user_id(event)
    status_filter = normalize_task_status(get_query_param(event, "status"))
    tasks = list_tasks_for_user(
        table=task_table(),
        index_name=tasks_user_created_at_index_name(),
        user_id=user_id,
        status_filter=status_filter,
    )
    return response(200, {"tasks": tasks})


def list_dashboard_finance_entries(event: dict) -> dict:
    user_id = resolve_dashboard_user_id(event)
    entry_type_filter = normalize_finance_entry_type(get_query_param(event, "entryType"))
    category_filter = get_query_param(event, "category")
    from_filter = get_query_param(event, "from")
    to_filter = get_query_param(event, "to")
    finance_entries = list_finance_entries_for_user(
        table=finance_table(),
        index_name=finance_user_transaction_at_index_name(),
        user_id=user_id,
        entry_type_filter=entry_type_filter,
        category_filter=category_filter,
        from_filter=from_filter,
        to_filter=to_filter,
    )
    return response(200, {"financeEntries": finance_entries})


def list_dashboard_schedule_events(event: dict) -> dict:
    resolve_dashboard_user_id(event)
    access_token = google_access_token()
    from_filter = get_query_param(event, "from") or utc_now_iso()
    to_filter = get_query_param(event, "to")
    schedule_type_filter = normalize_schedule_type(get_query_param(event, "scheduleType"))
    q_filter = get_query_param(event, "q")
    schedule_events = list_schedule_events_for_user(
        access_token=access_token,
        base_url=os.environ["GOOGLE_CALENDAR_API_BASE_URL"],
        calendar_id=os.environ.get("GOOGLE_CALENDAR_ID", "primary"),
        from_filter=from_filter,
        to_filter=to_filter,
        schedule_type_filter=schedule_type_filter,
        q_filter=q_filter,
    )
    return response(200, {"scheduleEvents": schedule_events})


def get_dashboard_summary(event: dict) -> dict:
    user_id = resolve_dashboard_user_id(event)
    tasks = list_tasks_for_user(
        table=task_table(),
        index_name=tasks_user_created_at_index_name(),
        user_id=user_id,
    )
    finance_entries = list_finance_entries_for_user(
        table=finance_table(),
        index_name=finance_user_transaction_at_index_name(),
        user_id=user_id,
    )
    schedule_events = list_schedule_events_for_user(
        access_token=google_access_token(),
        base_url=os.environ["GOOGLE_CALENDAR_API_BASE_URL"],
        calendar_id=os.environ.get("GOOGLE_CALENDAR_ID", "primary"),
        from_filter=utc_now_iso(),
        to_filter=None,
        schedule_type_filter=None,
        q_filter=None,
    )
    return response(
        200,
        {
            "taskCount": len(tasks),
            "openTaskCount": len([item for item in tasks if item["status"] != "done"]),
            "recentTasks": tasks[:5],
            "financeEntryCount": len(finance_entries),
            "recentFinanceEntries": finance_entries[:5],
            "upcomingScheduleCount": len(schedule_events),
            "upcomingScheduleEvents": schedule_events[:5],
        },
    )


def route(event: dict) -> dict:
    http_method = event.get("httpMethod", "")
    resource = event.get("resource", "")
    if resource == "/dashboard/bootstrap-link" and http_method == "POST":
        return bootstrap_link(event)
    if resource == "/dashboard/tasks" and http_method == "GET":
        return list_dashboard_tasks(event)
    if resource == "/dashboard/finance-entries" and http_method == "GET":
        return list_dashboard_finance_entries(event)
    if resource == "/dashboard/schedule-events" and http_method == "GET":
        return list_dashboard_schedule_events(event)
    if resource == "/dashboard/summary" and http_method == "GET":
        return get_dashboard_summary(event)
    return error_response(404, "route not found")


def main(event, context):
    try:
        return route(event)
    except ValueError as exc:
        logger.info("Dashboard API validation error: %s", exc)
        return error_response(400, str(exc))
    except PermissionError as exc:
        logger.info("Dashboard API permission error: %s", exc)
        return error_response(403, str(exc))
    except Exception:
        logger.exception("Dashboard API request failed")
        return error_response(500, "internal server error")
