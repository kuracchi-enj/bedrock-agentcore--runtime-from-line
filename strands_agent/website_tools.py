from __future__ import annotations

import json
import os
from urllib import error, request

from strands import tool


def website_api_base_url() -> str:
    return os.environ['WEBSITE_API_BASE_URL'].rstrip('/')


def invoke_website_api(
    *,
    method: str,
    path_suffix: str = '',
    provider_type: str,
    provider_user_id: str,
    body: dict | None = None,
):
    url = f"{website_api_base_url()}{path_suffix}"
    payload = None
    headers = {
        'Content-Type': 'application/json',
        'X-Provider-Type': provider_type,
        'X-Provider-User-Id': provider_user_id,
    }
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode('utf-8')

    req = request.Request(url, data=payload, headers=headers, method=method)
    try:
        with request.urlopen(req, timeout=20) as response:
            raw_body = response.read().decode('utf-8')
            if not raw_body:
                return {'statusCode': response.status}
            return json.loads(raw_body)
    except error.HTTPError as exc:
        raw_body = exc.read().decode('utf-8', errors='replace')
        try:
            detail = json.loads(raw_body)
        except json.JSONDecodeError:
            detail = {'message': raw_body or f'website api returned status {exc.code}'}
        raise RuntimeError(f'website api request failed: {detail}') from exc


def build_website_tools(provider_type: str | None, provider_user_id: str | None) -> list:
    if not provider_type or not provider_user_id:
        return []
    if not os.environ.get('WEBSITE_API_BASE_URL', '').strip():
        return []

    @tool
    def propose_website_update(changes_json: str, note: str = '') -> dict:
        """Create a website update request for the configured static site. changes_json must be a JSON object of allowed fields."""
        try:
            changes = json.loads(changes_json)
        except json.JSONDecodeError as exc:
            raise ValueError('changes_json must be valid JSON') from exc
        if not isinstance(changes, dict):
            raise ValueError('changes_json must be a JSON object')
        return invoke_website_api(
            method='POST',
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            body={
                'changes': changes,
                'note': note,
            },
        )

    @tool
    def list_website_update_requests() -> dict:
        """List website update requests visible to the current user."""
        return invoke_website_api(
            method='GET',
            provider_type=provider_type,
            provider_user_id=provider_user_id,
        )

    @tool
    def get_website_update_request(request_id: str) -> dict:
        """Get a single website update request by request ID."""
        return invoke_website_api(
            method='GET',
            path_suffix=f'/{request_id}',
            provider_type=provider_type,
            provider_user_id=provider_user_id,
        )

    @tool
    def approve_website_update(request_id: str) -> dict:
        """Approve a website update request and publish it to the configured site repository."""
        return invoke_website_api(
            method='POST',
            path_suffix=f'/{request_id}/approve',
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            body={},
        )

    @tool
    def reject_website_update(request_id: str, reason: str = '') -> dict:
        """Reject a website update request with an optional reason."""
        return invoke_website_api(
            method='POST',
            path_suffix=f'/{request_id}/reject',
            provider_type=provider_type,
            provider_user_id=provider_user_id,
            body={'reason': reason},
        )

    return [
        propose_website_update,
        list_website_update_requests,
        get_website_update_request,
        approve_website_update,
        reject_website_update,
    ]
