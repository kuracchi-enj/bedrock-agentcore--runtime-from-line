from __future__ import annotations

import json
from datetime import date, timedelta
from urllib import error, parse, request


LIFE_OS_MANAGED_KEY = "lifeOsManaged"
LIFE_OS_SCHEDULE_TYPE_KEY = "lifeOsScheduleType"


def is_life_os_managed(google_event: dict) -> bool:
    private_props = ((google_event.get("extendedProperties") or {}).get("private") or {})
    return private_props.get(LIFE_OS_MANAGED_KEY) == "true"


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


def fetch_access_token(
    *,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    token_url: str,
) -> str:
    payload = parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = request.Request(
        token_url,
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
    access_token: str,
    base_url: str,
    method: str,
    path: str,
    body: dict | None = None,
    query: list[tuple[str, str]] | None = None,
) -> dict | None:
    url = f"{base_url.rstrip('/')}{path}"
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
        try:
            detail = json.loads(raw_body)
        except json.JSONDecodeError:
            detail = {"error": {"message": raw_body or "google calendar api request failed"}}
        message = detail.get("error", {}).get("message") or "google calendar api request failed"
        raise RuntimeError(message) from exc


def list_schedule_events_for_user(
    *,
    access_token: str,
    base_url: str,
    calendar_id: str,
    from_filter: str,
    to_filter: str | None,
    schedule_type_filter: str | None,
    q_filter: str | None,
) -> list[dict]:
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
        access_token=access_token,
        base_url=base_url,
        method="GET",
        path=f"/calendars/{parse.quote(calendar_id, safe='')}/events",
        query=query,
    ) or {}
    return [google_event_to_response(item) for item in result.get("items", []) if item.get("id")]
