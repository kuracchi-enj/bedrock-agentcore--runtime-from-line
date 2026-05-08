from __future__ import annotations

from life_os_shared.common import get_header


def normalize_provider(provider_type: str) -> str:
    normalized = provider_type.strip().lower()
    if normalized not in {"line", "cognito"}:
        raise ValueError("provider type must be line or cognito")
    return normalized


def build_provider_identity_key(provider_type: str, provider_user_id: str) -> str:
    return f"{provider_type.upper()}#{provider_user_id}"


def resolve_internal_user_id(
    *,
    provider_type: str,
    provider_user_id: str,
    users_table,
    user_identity_links_table,
) -> str:
    normalized_provider = normalize_provider(provider_type)
    link_result = user_identity_links_table.get_item(
        Key={
            "provider_identity_key": build_provider_identity_key(
                normalized_provider,
                provider_user_id,
            )
        }
    )
    link_item = link_result.get("Item")
    if link_item is None:
        raise PermissionError("identity link not found")

    user_id = link_item["user_id"]
    user_result = users_table.get_item(Key={"user_id": user_id})
    user_item = user_result.get("Item")
    if user_item is None:
        raise PermissionError("user not found")
    if user_item.get("status") != "active":
        raise PermissionError("user is not active")
    return user_id


def resolve_internal_user_id_from_line_headers(event: dict, *, users_table, user_identity_links_table) -> str:
    provider_type = get_header(event, "X-Provider-Type")
    provider_user_id = get_header(event, "X-Provider-User-Id")
    if not provider_type or not provider_user_id:
        raise PermissionError("caller identity is required")
    return resolve_internal_user_id(
        provider_type=provider_type,
        provider_user_id=provider_user_id,
        users_table=users_table,
        user_identity_links_table=user_identity_links_table,
    )


def resolve_internal_user_id_from_cognito_claims(event: dict, *, users_table, user_identity_links_table) -> str:
    authorizer = ((event.get("requestContext") or {}).get("authorizer") or {})
    claims = authorizer.get("claims") or {}
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise PermissionError("cognito sub claim is required")
    return resolve_internal_user_id(
        provider_type="cognito",
        provider_user_id=sub.strip(),
        users_table=users_table,
        user_identity_links_table=user_identity_links_table,
    )


def get_cognito_claims(event: dict) -> dict:
    authorizer = ((event.get("requestContext") or {}).get("authorizer") or {})
    claims = authorizer.get("claims") or {}
    if not isinstance(claims, dict):
        return {}
    return claims
