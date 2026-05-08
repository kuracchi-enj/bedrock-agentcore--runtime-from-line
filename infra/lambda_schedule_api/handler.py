from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from urllib import error, parse, request

import boto3


logger = logging.getLogger()
logger.setLevel(logging.INFO)
dynamodb = boto3.resource("dynamodb")
secretsmanager = boto3.client("secretsmanager")
_secret_cache: dict[str, str] = {}

VALID_SCHEDULE_TYPES = {"general", "billing", "salary"}
LIFE_OS_MANAGED_KEY = "lifeOsManaged"
LIFE_OS_SCHEDULE_TYPE_KEY = "lifeOsScheduleType"


def users_table():
    return dynamodb.Table(os.environ["USERS_TABLE_NAME"])


def user_identity_links_table():
    return dynamodb.Table(os.environ["USER_IDENTITY_LINKS_TABLE_NAME"])


def get_secret(secret_name_env: str) -> str:
    secret_name = os.environ[secret_name_env]
    cached = _secret_cache.get(secret_name)
    if cached is not None:
        return cached
    response = secretsmanager.get_secret_value(SecretId=secret_name)
    secret_string = response["SecretString"]
    _secret_cache[secret_name] = secret_string
    return secret_string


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


def get_query_param(event: dict, key: str) -> str | None:
    params = event.get("queryStringParameters") or {}
    value = params.get(key)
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
        Key={"provider_identity_key": build_provider_identity_key(provider_type, provider_user_id)}
    )
    link_item = link_result.get("Item")
    if link_item is None:
        raise PermissionError("identity link not found")

    user_id = link_item["user_id"]
    user_result = users_table().get_item(Key={"user_id": user_id})
    user_item = user_result.get("Item")
    if user_item is None:
        raise PermissionError("user not found")
    if user_item.get("status") != "active":
        raise PermissionError("user is not active")
    return user_id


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


def normalize_schedule_type(value: object | None, *, required: bool, current_value: str = "general") -> str:
    if value is None:
        if required:
            return "general"
        return current_value
    if not isinstance(value, str):
        raise ValueError("scheduleType must be a string")
    normalized = value.strip()
    if normalized not in VALID_SCHEDULE_TYPES:
        raise ValueError("scheduleType must be one of general, billing, salary")
    return normalized


def normalize_all_day(value: object | None, *, required: bool, current_value: bool = False) -> bool:
    if value is None:
        return False if required else current_value
    if not isinstance(value, bool):
        raise ValueError("allDay must be a boolean")
    return value


def default_timezone() -> str:
    return os.environ.get("SCHEDULE_DEFAULT_TIMEZONE", "Asia/Tokyo")


def parse_date_string(value: str, field_name: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an ISO date (YYYY-MM-DD)") from exc


def parse_datetime_string(value: str, field_name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an ISO 8601 datetime") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field_name} must include a timezone offset")
    return parsed


def normalize_schedule_window(
    *,
    start_at: object,
    end_at: object,
    all_day: bool,
) -> tuple[str, str]:
    start_value = require_non_empty_string(start_at, "startAt")
    if all_day:
        start_date = parse_date_string(start_value, "startAt")
        if end_at is None:
            end_date = start_date
        else:
            end_value = require_non_empty_string(end_at, "endAt")
            end_date = parse_date_string(end_value, "endAt")
        if end_date < start_date:
            raise ValueError("endAt must be on or after startAt")
        return start_date.isoformat(), end_date.isoformat()

    end_value = require_non_empty_string(end_at, "endAt")
    start_dt = parse_datetime_string(start_value, "startAt")
    end_dt = parse_datetime_string(end_value, "endAt")
    if end_dt <= start_dt:
        raise ValueError("endAt must be later than startAt")
    return start_dt.isoformat(), end_dt.isoformat()


def google_token_url() -> str:
    return os.environ["GOOGLE_TOKEN_URL"]


def google_calendar_api_base_url() -> str:
    return os.environ["GOOGLE_CALENDAR_API_BASE_URL"].rstrip("/")


def google_calendar_id() -> str:
    return os.environ.get("GOOGLE_CALENDAR_ID", "primary").strip() or "primary"


def fetch_access_token() -> str:
    client_id = os.environ["GOOGLE_CLIENT_ID"].strip()
    client_secret = get_secret_value("GOOGLE_CLIENT_SECRET_SECRET_NAME", ("client_secret", "value"))
    refresh_token = get_secret_value("GOOGLE_REFRESH_TOKEN_SECRET_NAME", ("refresh_token", "value"))
    payload = parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = request.Request(
        google_token_url(),
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with request.urlopen(req, timeout=15) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    access_token = body.get("access_token")
    if not isinstance(access_token, str) or not access_token.strip():
        raise RuntimeError("google access token was not returned")
    return access_token.strip()


def google_api_request(
    *,
    method: str,
    path: str,
    body: dict | None = None,
    query: list[tuple[str, str]] | None = None,
) -> dict | None:
    access_token = fetch_access_token()
    url = f"{google_calendar_api_base_url()}{path}"
    if query:
        url = f"{url}?{parse.urlencode(query)}"
    payload = None
    headers = {"Authorization": f"Bearer {access_token}"}
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = request.Request(url, data=payload, headers=headers, method=method)
    try:
        with request.urlopen(req, timeout=20) as resp:
            raw_body = resp.read().decode("utf-8")
            if not raw_body:
                return None
            return json.loads(raw_body)
    except error.HTTPError as exc:
        raw_body = exc.read().decode("utf-8", errors="replace")
        logger.error("Google Calendar API request failed status=%s body=%s", exc.code, raw_body)
        try:
            detail = json.loads(raw_body)
        except json.JSONDecodeError:
            detail = {"error": {"message": raw_body or "google calendar api request failed"}}
        message = detail.get("error", {}).get("message") or "google calendar api request failed"
        raise RuntimeError(message) from exc


def build_google_event_body(
    *,
    title: str,
    description: str,
    location: str,
    start_at: str,
    end_at: str,
    all_day: bool,
    schedule_type: str,
    managed_by_life_os: bool,
    private_properties: dict[str, str] | None = None,
) -> dict:
    private_props = dict(private_properties or {})
    private_props[LIFE_OS_SCHEDULE_TYPE_KEY] = schedule_type
    if managed_by_life_os:
        private_props[LIFE_OS_MANAGED_KEY] = "true"
    else:
        private_props.pop(LIFE_OS_MANAGED_KEY, None)
    body = {
        "summary": title,
        "description": description,
        "location": location,
        "extendedProperties": {
            "private": private_props
        },
    }
    if all_day:
        start_date = parse_date_string(start_at, "startAt")
        end_date = parse_date_string(end_at, "endAt")
        body["start"] = {"date": start_date.isoformat()}
        body["end"] = {"date": (end_date + timedelta(days=1)).isoformat()}
    else:
        body["start"] = {"dateTime": start_at, "timeZone": default_timezone()}
        body["end"] = {"dateTime": end_at, "timeZone": default_timezone()}
    return body


def is_life_os_managed(google_event: dict) -> bool:
    private_props = ((google_event.get("extendedProperties") or {}).get("private") or {})
    return private_props.get(LIFE_OS_MANAGED_KEY) == "true"


def require_google_event(google_event: dict | None) -> dict:
    if not isinstance(google_event, dict) or not google_event.get("id"):
        raise LookupError("schedule event not found")
    return google_event


def google_event_to_response(google_event: dict) -> dict:
    start = google_event.get("start") or {}
    end = google_event.get("end") or {}
    all_day = "date" in start
    if all_day:
        start_at = start.get("date", "")
        end_date_raw = end.get("date", "")
        if end_date_raw:
            inclusive_end = date.fromisoformat(end_date_raw) - timedelta(days=1)
            end_at = inclusive_end.isoformat()
        else:
            end_at = start_at
    else:
        start_at = start.get("dateTime", "")
        end_at = end.get("dateTime", "")

    private_props = ((google_event.get("extendedProperties") or {}).get("private") or {})
    return {
        "eventId": google_event["id"],
        "title": google_event.get("summary", ""),
        "description": google_event.get("description", ""),
        "startAt": start_at,
        "endAt": end_at,
        "allDay": all_day,
        "location": google_event.get("location", ""),
        "scheduleType": private_props.get(LIFE_OS_SCHEDULE_TYPE_KEY, "general"),
        "managedByLifeOs": is_life_os_managed(google_event),
        "createdAt": google_event.get("created", ""),
        "updatedAt": google_event.get("updated", ""),
    }


def get_google_event(event_id: str) -> dict:
    return google_api_request(
        method="GET",
        path=f"/calendars/{parse.quote(google_calendar_id(), safe='')}/events/{parse.quote(event_id, safe='')}",
    ) or {}


def create_schedule_event(event: dict) -> dict:
    resolve_internal_user_id(event)
    payload = parse_json_body(event)
    title = require_non_empty_string(payload.get("title"), "title")
    description = normalize_optional_string(payload.get("description"), "description")
    location = normalize_optional_string(payload.get("location"), "location")
    all_day = normalize_all_day(payload.get("allDay"), required=False)
    schedule_type = normalize_schedule_type(payload.get("scheduleType"), required=False)
    start_at, end_at = normalize_schedule_window(
        start_at=payload.get("startAt"),
        end_at=payload.get("endAt"),
        all_day=all_day,
    )
    google_event = google_api_request(
        method="POST",
        path=f"/calendars/{parse.quote(google_calendar_id(), safe='')}/events",
        query=[("sendUpdates", "none")],
        body=build_google_event_body(
            title=title,
            description=description,
            location=location,
            start_at=start_at,
            end_at=end_at,
            all_day=all_day,
            schedule_type=schedule_type,
            managed_by_life_os=True,
        ),
    )
    return response(201, google_event_to_response(require_google_event(google_event)))


def list_schedule_events(event: dict) -> dict:
    resolve_internal_user_id(event)
    from_filter = get_query_param(event, "from") or utc_now_iso()
    to_filter = get_query_param(event, "to")
    schedule_type_filter = get_query_param(event, "scheduleType")
    q_filter = get_query_param(event, "q")

    parse_datetime_string(from_filter, "from")
    if to_filter is not None:
        parse_datetime_string(to_filter, "to")
    if schedule_type_filter is not None:
        normalize_schedule_type(schedule_type_filter, required=False)

    query = [
        ("singleEvents", "true"),
        ("orderBy", "startTime"),
        ("showDeleted", "false"),
        ("timeMin", from_filter),
    ]
    if to_filter is not None:
        query.append(("timeMax", to_filter))
    if schedule_type_filter is not None:
        query.append(("privateExtendedProperty", f"{LIFE_OS_SCHEDULE_TYPE_KEY}={schedule_type_filter}"))
    if q_filter is not None:
        query.append(("q", q_filter))

    result = google_api_request(
        method="GET",
        path=f"/calendars/{parse.quote(google_calendar_id(), safe='')}/events",
        query=query,
    ) or {}
    items = [google_event_to_response(item) for item in result.get("items", []) if item.get("id")]
    return response(200, {"scheduleEvents": items})


def get_schedule_event(event: dict, event_id: str) -> dict:
    resolve_internal_user_id(event)
    try:
        google_event = require_google_event(get_google_event(event_id))
    except LookupError:
        return error_response(404, "schedule event not found")
    return response(200, google_event_to_response(google_event))


def update_schedule_event(event: dict, event_id: str) -> dict:
    resolve_internal_user_id(event)
    payload = parse_json_body(event)
    try:
        current_event = require_google_event(get_google_event(event_id))
    except LookupError:
        return error_response(404, "schedule event not found")

    current_response = google_event_to_response(current_event)
    title = current_response["title"]
    description = current_response["description"]
    location = current_response["location"]
    all_day = current_response["allDay"]
    schedule_type = current_response["scheduleType"]
    start_at = current_response["startAt"]
    end_at = current_response["endAt"]
    current_private_properties = dict(((current_event.get("extendedProperties") or {}).get("private") or {}))
    managed_by_life_os = is_life_os_managed(current_event)

    if "title" in payload:
        title = require_non_empty_string(payload.get("title"), "title")
    if "description" in payload:
        description = normalize_optional_string(payload.get("description"), "description")
    if "location" in payload:
        location = normalize_optional_string(payload.get("location"), "location")
    if "allDay" in payload:
        all_day = normalize_all_day(payload.get("allDay"), required=False, current_value=all_day)
    if "scheduleType" in payload:
        schedule_type = normalize_schedule_type(payload.get("scheduleType"), required=False, current_value=schedule_type)
    if "startAt" in payload:
        start_at = require_non_empty_string(payload.get("startAt"), "startAt")
    if "endAt" in payload:
        end_at = require_non_empty_string(payload.get("endAt"), "endAt")

    if all_day:
        try:
            parse_date_string(end_at, "endAt")
        except ValueError:
            end_at = start_at

    private_properties = current_private_properties
    if "scheduleType" not in payload and LIFE_OS_SCHEDULE_TYPE_KEY not in private_properties:
        schedule_type = "general"

    normalized_start_at, normalized_end_at = normalize_schedule_window(
        start_at=start_at,
        end_at=end_at,
        all_day=all_day,
    )
    google_event = google_api_request(
        method="PATCH",
        path=f"/calendars/{parse.quote(google_calendar_id(), safe='')}/events/{parse.quote(event_id, safe='')}",
        query=[("sendUpdates", "none")],
        body=build_google_event_body(
            title=title,
            description=description,
            location=location,
            start_at=normalized_start_at,
            end_at=normalized_end_at,
            all_day=all_day,
            schedule_type=schedule_type,
            managed_by_life_os=managed_by_life_os,
            private_properties=private_properties,
        ),
    )
    return response(200, google_event_to_response(require_google_event(google_event)))


def delete_schedule_event_for_user(event: dict, event_id: str) -> dict:
    resolve_internal_user_id(event)
    try:
        require_google_event(get_google_event(event_id))
    except LookupError:
        return error_response(404, "schedule event not found")
    google_api_request(
        method="DELETE",
        path=f"/calendars/{parse.quote(google_calendar_id(), safe='')}/events/{parse.quote(event_id, safe='')}",
        query=[("sendUpdates", "none")],
    )
    return response(204)


def route(event: dict) -> dict:
    http_method = event.get("httpMethod", "")
    resource = event.get("resource", "")
    path_parameters = event.get("pathParameters") or {}
    event_id = path_parameters.get("eventId")

    if resource == "/schedule-events" and http_method == "POST":
        return create_schedule_event(event)
    if resource == "/schedule-events" and http_method == "GET":
        return list_schedule_events(event)
    if resource == "/schedule-events/{eventId}" and http_method == "GET" and event_id:
        return get_schedule_event(event, event_id)
    if resource == "/schedule-events/{eventId}" and http_method == "PUT" and event_id:
        return update_schedule_event(event, event_id)
    if resource == "/schedule-events/{eventId}" and http_method == "DELETE" and event_id:
        return delete_schedule_event_for_user(event, event_id)
    return error_response(404, "route not found")


def main(event, context):
    try:
        return route(event)
    except ValueError as exc:
        logger.info("Schedule API validation error: %s", exc)
        return error_response(400, str(exc))
    except PermissionError as exc:
        logger.info("Schedule API permission error: %s", exc)
        return error_response(401, str(exc))
    except RuntimeError as exc:
        logger.info("Schedule API upstream error: %s", exc)
        return error_response(502, str(exc))
    except Exception:
        logger.exception("Schedule API request failed")
        return error_response(500, "internal server error")
