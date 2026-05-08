from __future__ import annotations

import json
from decimal import Decimal

from boto3.dynamodb.conditions import Key


def _decimal_default(value):
    if isinstance(value, Decimal):
        if value % 1 == 0:
            return int(value)
        return float(value)
    raise TypeError(f"unsupported type: {type(value)!r}")


def deserialize_item(item: dict | None) -> dict | None:
    if item is None:
        return None
    return json.loads(json.dumps(item, default=_decimal_default))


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


def list_tasks_for_user(*, table, index_name: str, user_id: str, status_filter: str | None = None) -> list[dict]:
    query_result = table.query(
        IndexName=index_name,
        KeyConditionExpression=Key("user_id").eq(user_id),
        ScanIndexForward=False,
    )
    items = [task_to_response(deserialize_item(item)) for item in query_result.get("Items", [])]
    if status_filter is not None:
        items = [item for item in items if item["status"] == status_filter]
    return items
