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


def finance_entry_to_response(item: dict) -> dict:
    return {
        "entryId": item["entry_id"],
        "entryType": item["entry_type"],
        "amount": item["amount"],
        "currency": item["currency"],
        "counterparty": item["counterparty"],
        "category": item["category"],
        "note": item["note"],
        "transactionAt": item["transaction_at"],
        "createdAt": item["created_at"],
        "updatedAt": item["updated_at"],
    }


def list_finance_entries_for_user(
    *,
    table,
    index_name: str,
    user_id: str,
    entry_type_filter: str | None = None,
    category_filter: str | None = None,
    from_filter: str | None = None,
    to_filter: str | None = None,
) -> list[dict]:
    query_result = table.query(
        IndexName=index_name,
        KeyConditionExpression=Key("user_id").eq(user_id),
        ScanIndexForward=False,
    )
    items = [deserialize_item(item) for item in query_result.get("Items", [])]
    if entry_type_filter is not None:
        items = [item for item in items if item["entry_type"] == entry_type_filter]
    if category_filter is not None:
        items = [item for item in items if item["category"] == category_filter]
    if from_filter is not None:
        items = [item for item in items if item["transaction_at"] >= from_filter]
    if to_filter is not None:
        items = [item for item in items if item["transaction_at"] <= to_filter]
    return [finance_entry_to_response(item) for item in items]
