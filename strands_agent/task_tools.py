from __future__ import annotations

import json
import os
from urllib import error, parse, request

from strands import tool


def task_api_base_url() -> str:
    return os.environ["TASK_API_BASE_URL"].rstrip("/")


def invoke_task_api(
    *,
    method: str,
    path_suffix: str = "",
    provider_type: str,
    provider_user_id: str,
    body: dict | None = None,
    query: dict[str, str] | None = None,
):
    url = f"{task_api_base_url()}{path_suffix}"
    if query:
        encoded_query = parse.urlencode(query)
        url = f"{url}?{encoded_query}"

    payload = None
    headers = {
        "Content-Type": "application/json",
        "X-Provider-Type": provider_type,
        "X-Provider-User-Id": provider_user_id,
    }
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")

    req = request.Request(
        url,
        data=payload,
        headers=headers,
        method=method,
    )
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
            detail = {"message": raw_body or f"task api returned status {exc.code}"}
        raise RuntimeError(f"task api request failed: {detail}") from exc


def build_task_tools(provider_type: str | None, provider_user_id: str | None) -> list:
    if not provider_type or not provider_user_id:
        return []

    @tool
    def create_task(
        title: str,
        description: str = "",
        status: str = "todo",
        due_date: str = "",
    ) -> dict:
        """Create a task for the current user."""
        return invoke_task_api(
            method="POST",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            body={
                "title": title,
                "description": description,
                "status": status,
                "dueDate": due_date,
            },
        )

    @tool
    def list_tasks(status: str = "") -> dict:
        """List tasks for the current user. Optionally filter by status."""
        query = {}
        if status.strip():
            query["status"] = status.strip()
        return invoke_task_api(
            method="GET",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            query=query or None,
        )

    @tool
    def get_task(task_id: str) -> dict:
        """Get a single task owned by the current user."""
        return invoke_task_api(
            method="GET",
            path_suffix=f"/{task_id}",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
        )

    @tool
    def update_task(
        task_id: str,
        title: str | None = None,
        description: str | None = None,
        status: str | None = None,
        due_date: str | None = None,
    ) -> dict:
        """Update a task owned by the current user. Only provided fields are changed."""
        body = {}
        if title is not None:
            body["title"] = title
        if description is not None:
            body["description"] = description
        if status is not None:
            body["status"] = status
        if due_date is not None:
            body["dueDate"] = due_date
        return invoke_task_api(
            method="PUT",
            path_suffix=f"/{task_id}",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            body=body,
        )

    @tool
    def delete_task(task_id: str) -> dict:
        """Delete a task owned by the current user."""
        return invoke_task_api(
            method="DELETE",
            path_suffix=f"/{task_id}",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
        )

    return [create_task, list_tasks, get_task, update_task, delete_task]
