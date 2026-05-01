from __future__ import annotations

import os
from datetime import datetime, timezone

import boto3


dynamodb = boto3.resource("dynamodb")


def users_table():
    return dynamodb.Table(os.environ["USERS_TABLE_NAME"])


def user_identity_links_table():
    return dynamodb.Table(os.environ["USER_IDENTITY_LINKS_TABLE_NAME"])


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def seed_user(initial_user_id: str, initial_user_display_name: str, initial_line_user_id: str) -> None:
    now = utc_now_iso()
    users_table().put_item(
        Item={
            "user_id": initial_user_id,
            "display_name": initial_user_display_name,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        }
    )
    user_identity_links_table().put_item(
        Item={
            "provider_identity_key": f"LINE#{initial_line_user_id}",
            "provider": "line",
            "provider_user_id": initial_line_user_id,
            "user_id": initial_user_id,
            "created_at": now,
        }
    )


def main(event, context):
    request_type = event["RequestType"]
    properties = event.get("ResourceProperties") or {}
    initial_user_id = properties["InitialUserId"]
    initial_user_display_name = properties["InitialUserDisplayName"]
    initial_line_user_id = properties["InitialLineUserId"]

    if request_type in {"Create", "Update"}:
        seed_user(initial_user_id, initial_user_display_name, initial_line_user_id)

    return {
        "PhysicalResourceId": f"task-user-bootstrap:{initial_user_id}",
    }
