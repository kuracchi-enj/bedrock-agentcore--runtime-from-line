from __future__ import annotations

import json
from datetime import datetime, timezone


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
