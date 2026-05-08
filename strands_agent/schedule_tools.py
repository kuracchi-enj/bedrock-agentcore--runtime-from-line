from __future__ import annotations

import json
import os
from urllib import error, parse, request

from strands import tool


def schedule_api_base_url() -> str:
    return os.environ["SCHEDULE_API_BASE_URL"].rstrip("/")


def invoke_schedule_api(
    *,
    method: str,
    path_suffix: str = "",
    provider_type: str,
    provider_user_id: str,
    body: dict | None = None,
    query: dict[str, str] | None = None,
):
    url = f"{schedule_api_base_url()}{path_suffix}"
    if query:
        url = f"{url}?{parse.urlencode(query)}"

    payload = None
    headers = {
        "Content-Type": "application/json",
        "X-Provider-Type": provider_type,
        "X-Provider-User-Id": provider_user_id,
    }
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")

    req = request.Request(url, data=payload, headers=headers, method=method)
    try:
        with request.urlopen(req, timeout=10) as response:
            raw_body = response.read().decode("utf-8")
            if not raw_body:
                return {"statusCode": response.status}
            return json.loads(raw_body)
    except error.HTTPError as exc:
        raw_body = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw_body)
        except json.JSONDecodeError:
            detail = {"message": raw_body or f"schedule api returned status {exc.code}"}
        raise RuntimeError(f"schedule api request failed: {detail}") from exc


def build_schedule_tools(provider_type: str | None, provider_user_id: str | None) -> list:
    if not provider_type or not provider_user_id:
        return []

    @tool
    def create_schedule_event(
        title: str,
        start_at: str,
        end_at: str = "",
        all_day: bool = False,
        description: str = "",
        location: str = "",
        schedule_type: str = "general",
    ) -> dict:
        """Create a schedule event for the current user."""
        body = {
            "title": title,
            "startAt": start_at,
            "allDay": all_day,
            "description": description,
            "location": location,
            "scheduleType": schedule_type,
        }
        if end_at:
            body["endAt"] = end_at
        return invoke_schedule_api(
            method="POST",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            body=body,
        )

    @tool
    def list_schedule_events(
        from_datetime: str = "",
        to_datetime: str = "",
        schedule_type: str = "",
        q: str = "",
    ) -> dict:
        """List schedule events for the current user, optionally filtered."""
        query = {}
        if from_datetime.strip():
            query["from"] = from_datetime.strip()
        if to_datetime.strip():
            query["to"] = to_datetime.strip()
        if schedule_type.strip():
            query["scheduleType"] = schedule_type.strip()
        if q.strip():
            query["q"] = q.strip()
        return invoke_schedule_api(
            method="GET",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            query=query or None,
        )

    @tool
    def get_schedule_event(event_id: str) -> dict:
        """Get a single schedule event owned by the current user."""
        return invoke_schedule_api(
            method="GET",
            path_suffix=f"/{event_id}",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
        )

    @tool
    def update_schedule_event(
        event_id: str,
        title: str | None = None,
        start_at: str | None = None,
        end_at: str | None = None,
        all_day: bool | None = None,
        description: str | None = None,
        location: str | None = None,
        schedule_type: str | None = None,
    ) -> dict:
        """Update a schedule event owned by the current user. Only provided fields are changed."""
        body = {}
        if title is not None:
            body["title"] = title
        if start_at is not None:
            body["startAt"] = start_at
        if end_at is not None:
            body["endAt"] = end_at
        if all_day is not None:
            body["allDay"] = all_day
        if description is not None:
            body["description"] = description
        if location is not None:
            body["location"] = location
        if schedule_type is not None:
            body["scheduleType"] = schedule_type
        return invoke_schedule_api(
            method="PUT",
            path_suffix=f"/{event_id}",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            body=body,
        )

    @tool
    def delete_schedule_event(event_id: str) -> dict:
        """Delete a schedule event owned by the current user."""
        return invoke_schedule_api(
            method="DELETE",
            path_suffix=f"/{event_id}",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
        )

    return [
        create_schedule_event,
        list_schedule_events,
        get_schedule_event,
        update_schedule_event,
        delete_schedule_event,
    ]
