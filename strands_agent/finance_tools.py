from __future__ import annotations

import json
import os
from urllib import error, parse, request

from strands import tool


def finance_api_base_url() -> str:
    return os.environ["FINANCE_API_BASE_URL"].rstrip("/")


def invoke_finance_api(
    *,
    method: str,
    path_suffix: str = "",
    provider_type: str,
    provider_user_id: str,
    body: dict | None = None,
    query: dict[str, str] | None = None,
):
    url = f"{finance_api_base_url()}{path_suffix}"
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
            detail = {"message": raw_body or f"finance api returned status {exc.code}"}
        raise RuntimeError(f"finance api request failed: {detail}") from exc


def build_finance_tools(provider_type: str | None, provider_user_id: str | None) -> list:
    if not provider_type or not provider_user_id:
        return []

    @tool
    def create_finance_entry(
        entry_type: str,
        amount: int,
        category: str,
        transaction_at: str,
        counterparty: str = "",
        note: str = "",
        currency: str = "JPY",
    ) -> dict:
        """Create a finance entry for the current user."""
        return invoke_finance_api(
            method="POST",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            body={
                "entryType": entry_type,
                "amount": amount,
                "category": category,
                "transactionAt": transaction_at,
                "counterparty": counterparty,
                "note": note,
                "currency": currency,
            },
        )

    @tool
    def list_finance_entries(
        entry_type: str = "",
        category: str = "",
        from_datetime: str = "",
        to_datetime: str = "",
    ) -> dict:
        """List finance entries for the current user, optionally filtered."""
        query = {}
        if entry_type.strip():
            query["entryType"] = entry_type.strip()
        if category.strip():
            query["category"] = category.strip()
        if from_datetime.strip():
            query["from"] = from_datetime.strip()
        if to_datetime.strip():
            query["to"] = to_datetime.strip()
        return invoke_finance_api(
            method="GET",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            query=query or None,
        )

    @tool
    def get_finance_entry(entry_id: str) -> dict:
        """Get a single finance entry owned by the current user."""
        return invoke_finance_api(
            method="GET",
            path_suffix=f"/{entry_id}",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
        )

    @tool
    def update_finance_entry(
        entry_id: str,
        entry_type: str | None = None,
        amount: int | None = None,
        category: str | None = None,
        transaction_at: str | None = None,
        counterparty: str | None = None,
        note: str | None = None,
        currency: str | None = None,
    ) -> dict:
        """Update a finance entry owned by the current user. Only provided fields are changed."""
        body = {}
        if entry_type is not None:
            body["entryType"] = entry_type
        if amount is not None:
            body["amount"] = amount
        if category is not None:
            body["category"] = category
        if transaction_at is not None:
            body["transactionAt"] = transaction_at
        if counterparty is not None:
            body["counterparty"] = counterparty
        if note is not None:
            body["note"] = note
        if currency is not None:
            body["currency"] = currency
        return invoke_finance_api(
            method="PUT",
            path_suffix=f"/{entry_id}",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            body=body,
        )

    @tool
    def delete_finance_entry(entry_id: str) -> dict:
        """Delete a finance entry owned by the current user."""
        return invoke_finance_api(
            method="DELETE",
            path_suffix=f"/{entry_id}",
            provider_type=provider_type,
            provider_user_id=provider_user_id,
        )

    return [
        create_finance_entry,
        list_finance_entries,
        get_finance_entry,
        update_finance_entry,
        delete_finance_entry,
    ]
