from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from urllib import error, request

import boto3


logger = logging.getLogger()
logger.setLevel(logging.INFO)
dynamodb = boto3.resource("dynamodb")
secretsmanager = boto3.client("secretsmanager")
agentcore = None
_secret_cache = {}

FALLBACK_REPLY_TEXT = "今は応答を生成できませんでした。少し時間をおいてもう一度送ってください。"


def get_secret(secret_name_env: str) -> str:
    secret_name = os.environ[secret_name_env]
    cached = _secret_cache.get(secret_name)
    if cached is not None:
        return cached

    response = secretsmanager.get_secret_value(SecretId=secret_name)
    secret_value = response["SecretString"]
    _secret_cache[secret_name] = secret_value
    return secret_value


def table():
    return dynamodb.Table(os.environ["CONVERSATION_TABLE_NAME"])


def agentcore_client():
    global agentcore
    if agentcore is None:
        region_name = os.environ.get("AGENTCORE_AWS_REGION") or os.environ.get("AWS_REGION")
        agentcore = boto3.client("bedrock-agentcore", region_name=region_name)
    return agentcore


def iso_timestamp_from_millis(timestamp_ms: int | None) -> str:
    if timestamp_ms is None:
        return datetime.now(timezone.utc).isoformat()
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc).isoformat()


def build_partition_key(line_event: dict) -> str:
    source = line_event.get("source") or {}
    line_user_id = source.get("userId")
    if line_user_id:
        return f"USER#{line_user_id}"
    source_type = source.get("type", "unknown")
    fallback_id = line_event.get("webhookEventId", "unknown")
    return f"SOURCE#{source_type}#{fallback_id}"


def build_sort_key(timestamp_ms: int | None, event_kind: str, event_id: str) -> str:
    timestamp_component = str(timestamp_ms or 0).zfill(13)
    return f"TS#{timestamp_component}#{event_kind}#{event_id}"


def summarize_event(line_event: dict) -> dict:
    message = line_event.get("message") or {}
    source = line_event.get("source") or {}
    return {
        "webhookEventId": line_event.get("webhookEventId"),
        "type": line_event.get("type"),
        "messageType": message.get("type"),
        "sourceType": source.get("type"),
        "timestamp": line_event.get("timestamp"),
    }


def get_runtime_session_id(line_event: dict) -> str | None:
    source = line_event.get("source") or {}
    user_id = source.get("userId")
    if not user_id:
        return None

    namespace = os.environ.get("AGENTCORE_SESSION_NAMESPACE", "").strip()
    if not namespace:
        return user_id
    return f"{user_id}:{namespace}"


def get_fallback_reply_text() -> str:
    return os.environ.get("AGENTCORE_FALLBACK_REPLY_TEXT", FALLBACK_REPLY_TEXT)


def put_item(item: dict) -> None:
    table().put_item(Item=item)


def store_incoming_event(request_id: str, destination: str | None, line_event: dict) -> None:
    message = line_event.get("message") or {}
    source = line_event.get("source") or {}
    event_id = line_event.get("webhookEventId", "unknown")
    timestamp_ms = line_event.get("timestamp")
    item = {
        "pk": build_partition_key(line_event),
        "sk": build_sort_key(timestamp_ms, "incoming", event_id),
        "event_kind": "incoming",
        "webhook_event_id": event_id,
        "message_type": message.get("type", "unknown"),
        "text": message.get("text", ""),
        "source_type": source.get("type", "unknown"),
        "line_user_id": source.get("userId", ""),
        "line_destination": destination or "",
        "request_id": request_id,
        "created_at": iso_timestamp_from_millis(timestamp_ms),
    }
    put_item(item)


def store_outgoing_event(
    request_id: str,
    destination: str | None,
    line_event: dict,
    reply_text: str,
) -> None:
    source = line_event.get("source") or {}
    event_id = line_event.get("webhookEventId", "unknown")
    timestamp_ms = line_event.get("timestamp")
    item = {
        "pk": build_partition_key(line_event),
        "sk": build_sort_key(timestamp_ms, "outgoing", event_id),
        "event_kind": "outgoing",
        "webhook_event_id": event_id,
        "message_type": "text",
        "text": reply_text,
        "source_type": source.get("type", "unknown"),
        "line_user_id": source.get("userId", ""),
        "line_destination": destination or "",
        "request_id": request_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    put_item(item)


def reply_text_message(reply_token: str, text: str) -> None:
    channel_access_token = get_secret("LINE_CHANNEL_ACCESS_TOKEN_NAME")
    payload = json.dumps(
        {
            "replyToken": reply_token,
            "messages": [
                {
                    "type": "text",
                    "text": text,
                }
            ],
        }
    ).encode("utf-8")

    req = request.Request(
        "https://api.line.me/v2/bot/message/reply",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {channel_access_token}",
        },
        method="POST",
    )

    with request.urlopen(req, timeout=10) as response:
        logger.info("LINE reply API returned status %s", response.status)


def parse_agentcore_response_body(body: str) -> str:
    payload = json.loads(body)
    if isinstance(payload, dict):
        if isinstance(payload.get("message"), str) and payload["message"].strip():
            return payload["message"].strip()
        if isinstance(payload.get("result"), str) and payload["result"].strip():
            return payload["result"].strip()
    raise ValueError("agentcore response did not contain a text message")


def invoke_agentcore_runtime(runtime_session_id: str, line_user_id: str, text: str) -> str:
    runtime_arn = os.environ["AGENTCORE_RUNTIME_ARN"]
    response = agentcore_client().invoke_agent_runtime(
        agentRuntimeArn=runtime_arn,
        runtimeSessionId=runtime_session_id,
        contentType="application/json",
        accept="application/json",
        payload=json.dumps(
            {
                "prompt": text,
                "identity": {
                    "providerType": "line",
                    "providerUserId": line_user_id,
                },
            }
        ).encode("utf-8"),
    )
    status_code = response.get("statusCode", 500)
    body = response["response"].read().decode("utf-8")
    if status_code >= 400:
        raise RuntimeError(f"agentcore runtime returned status {status_code}")
    return parse_agentcore_response_body(body)


def main(event, context):
    request_id = event.get("requestId", context.aws_request_id)
    destination = event.get("destination")
    events = event.get("events") or []
    handled = 0
    reply_attempted = 0
    reply_success = 0

    for line_event in events:
        handled += 1
        store_incoming_event(request_id, destination, line_event)
        webhook_event_id = line_event.get("webhookEventId", "unknown")

        if line_event.get("type") != "message":
            continue

        message = line_event.get("message") or {}
        if message.get("type") != "text":
            continue

        reply_token = line_event.get("replyToken")
        text = message.get("text")
        if not reply_token or text is None:
            continue

        reply_attempted += 1
        runtime_session_id = get_runtime_session_id(line_event)
        line_user_id = (line_event.get("source") or {}).get("userId")
        reply_text = get_fallback_reply_text()
        agentcore_success = False

        try:
            if not runtime_session_id or not line_user_id:
                raise ValueError("LINE userId is required for runtime session")

            reply_text = invoke_agentcore_runtime(runtime_session_id, line_user_id, text)
            agentcore_success = True
        except Exception:
            logger.exception(
                "AgentCore invocation failed request_id=%s webhook_event_id=%s runtime_session_id=%s",
                request_id,
                webhook_event_id,
                runtime_session_id or "unknown",
            )

        try:
            reply_text_message(reply_token, reply_text)
            store_outgoing_event(request_id, destination, line_event, reply_text)
            reply_success += 1
            logger.info(
                "Processed LINE text message request_id=%s webhook_event_id=%s runtime_session_id=%s agentcore_success=%s reply_success=%s",
                request_id,
                webhook_event_id,
                runtime_session_id or "unknown",
                agentcore_success,
                True,
            )
        except error.HTTPError as exc:
            response_body = exc.read().decode("utf-8", errors="replace")
            logger.error(
                "LINE reply API failed request_id=%s webhook_event_id=%s runtime_session_id=%s status=%s body=%s",
                request_id,
                webhook_event_id,
                runtime_session_id or "unknown",
                exc.code,
                response_body,
            )
        except error.URLError:
            logger.exception(
                "LINE reply API network error request_id=%s webhook_event_id=%s runtime_session_id=%s",
                request_id,
                webhook_event_id,
                runtime_session_id or "unknown",
            )

    logger.info(
        "Processed LINE events request_id=%s handled=%s reply_attempted=%s reply_success=%s",
        request_id,
        handled,
        reply_attempted,
        reply_success,
    )

    return {
        "handled": handled > 0,
        "reply_attempted": reply_attempted > 0,
        "reply_status": "success" if reply_attempted == reply_success else "partial_or_none",
        "processed_event_count": handled,
    }
