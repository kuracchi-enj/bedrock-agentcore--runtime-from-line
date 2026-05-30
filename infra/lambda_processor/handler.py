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
s3 = boto3.client("s3")
agentcore = None
_secret_cache = {}

FALLBACK_REPLY_TEXT = "今は応答を生成できませんでした。少し時間をおいてもう一度送ってください。"
SESSION_CLEAR_REPLY_TEXT = "セッションをクリアしました。ここから新しい会話として扱います。"
SESSION_CLEAR_COMMANDS = {"クリア", "clear", "CLEAR", "ｸﾘｱ"}
SESSION_META_SORT_KEY = "META#SESSION"
IMAGE_ANALYSIS_PROMPT = (
    "この画像を解析し、必要に応じてタスク管理や家計簿管理の tool を使ってください。"
    "曖昧なら確認質問を1つだけ返してください。"
)
LINE_CONTENT_API_BASE_URL = "https://api-data.line.me/v2/bot/message"
SUPPORTED_IMAGE_CONTENT_TYPES = {
    "image/jpeg": "jpeg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
}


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


def s3_client():
    return s3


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


def get_line_user_id(line_event: dict) -> str | None:
    source = line_event.get("source") or {}
    user_id = source.get("userId")
    if not isinstance(user_id, str) or not user_id.strip():
        return None
    return user_id.strip()


def get_session_meta_partition_key(line_user_id: str) -> str:
    return f"USER#{line_user_id}"


def get_session_meta_item(line_user_id: str) -> dict:
    response = table().get_item(
        Key={
            "pk": get_session_meta_partition_key(line_user_id),
            "sk": SESSION_META_SORT_KEY,
        }
    )
    item = response.get("Item") or {}
    return item if isinstance(item, dict) else {}


def get_session_version(line_user_id: str) -> str:
    item = get_session_meta_item(line_user_id)
    value = item.get("session_version")
    if not isinstance(value, str):
        return ""
    return value.strip()


def save_session_version(line_user_id: str, session_version: str, *, request_id: str) -> None:
    put_item(
        {
            "pk": get_session_meta_partition_key(line_user_id),
            "sk": SESSION_META_SORT_KEY,
            "session_version": session_version,
            "request_id": request_id,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    )


def reset_runtime_session(line_event: dict, *, request_id: str) -> str | None:
    line_user_id = get_line_user_id(line_event)
    if not line_user_id:
        return None
    timestamp_ms = line_event.get("timestamp")
    session_version = str(timestamp_ms or int(datetime.now(timezone.utc).timestamp() * 1000))
    save_session_version(line_user_id, session_version, request_id=request_id)
    return session_version


def get_runtime_session_id(line_event: dict) -> str | None:
    user_id = get_line_user_id(line_event)
    if not user_id:
        return None

    namespace = os.environ.get("AGENTCORE_SESSION_NAMESPACE", "").strip()
    base_session_id = f"{user_id}:{namespace}" if namespace else user_id
    session_version = get_session_version(user_id)
    if session_version:
        return f"{base_session_id}:{session_version}"
    return base_session_id


def is_session_clear_command(text: str | None) -> bool:
    if not isinstance(text, str):
        return False
    normalized = text.strip()
    return normalized in SESSION_CLEAR_COMMANDS


def get_fallback_reply_text() -> str:
    return os.environ.get("AGENTCORE_FALLBACK_REPLY_TEXT", FALLBACK_REPLY_TEXT)


def get_image_analysis_prompt() -> str:
    return os.environ.get("AGENTCORE_IMAGE_PROMPT", IMAGE_ANALYSIS_PROMPT)


def get_line_content_bucket_name() -> str:
    return os.environ["LINE_CONTENT_BUCKET_NAME"]


def put_item(item: dict) -> None:
    table().put_item(Item=item)


def store_incoming_event(
    request_id: str,
    destination: str | None,
    line_event: dict,
    *,
    content_type: str = "",
    s3_bucket: str = "",
    s3_key: str = "",
) -> None:
    message = line_event.get("message") or {}
    source = line_event.get("source") or {}
    event_id = line_event.get("webhookEventId", "unknown")
    timestamp_ms = line_event.get("timestamp")
    content_provider = message.get("contentProvider") or {}
    item = {
        "pk": build_partition_key(line_event),
        "sk": build_sort_key(timestamp_ms, "incoming", event_id),
        "event_kind": "incoming",
        "webhook_event_id": event_id,
        "message_type": message.get("type", "unknown"),
        "line_message_id": message.get("id", ""),
        "content_provider_type": content_provider.get("type", ""),
        "content_type": content_type,
        "s3_bucket": s3_bucket,
        "s3_key": s3_key,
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


def build_agentcore_payload(
    *,
    prompt: str,
    line_user_id: str,
    runtime_session_id: str,
    attachments: list[dict] | None = None,
) -> bytes:
    payload = {
        "prompt": prompt,
        "runtimeSessionId": runtime_session_id,
        "identity": {
            "providerType": "line",
            "providerUserId": line_user_id,
        },
    }
    if attachments:
        payload["attachments"] = attachments
    return json.dumps(payload).encode("utf-8")


def invoke_agentcore_runtime(
    runtime_session_id: str,
    line_user_id: str,
    prompt: str,
    *,
    attachments: list[dict] | None = None,
) -> str:
    runtime_arn = os.environ["AGENTCORE_RUNTIME_ARN"]
    payload_bytes = build_agentcore_payload(
        prompt=prompt,
        line_user_id=line_user_id,
        runtime_session_id=runtime_session_id,
        attachments=attachments,
    )
    try:
        payload_summary = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        payload_summary = {"runtimeSessionId": runtime_session_id, "identity": {"providerUserId": line_user_id}}
    logger.info(
        "agentcore_payload_debug runtime_session_id=%s identity=%s attachments=%s",
        payload_summary.get("runtimeSessionId"),
        payload_summary.get("identity"),
        len(payload_summary.get("attachments") or []),
    )
    print(
        "agentcore_payload_debug "
        f"runtime_session_id={payload_summary.get('runtimeSessionId')} "
        f"identity={payload_summary.get('identity')} "
        f"attachments={len(payload_summary.get('attachments') or [])}",
        flush=True,
    )
    response = agentcore_client().invoke_agent_runtime(
        agentRuntimeArn=runtime_arn,
        runtimeSessionId=runtime_session_id,
        contentType="application/json",
        accept="application/json",
        payload=payload_bytes,
    )
    status_code = response.get("statusCode", 500)
    body = response["response"].read().decode("utf-8")
    if status_code >= 400:
        raise RuntimeError(f"agentcore runtime returned status {status_code}")
    return parse_agentcore_response_body(body)


def normalize_image_content_type(content_type: str | None) -> tuple[str, str]:
    normalized = (content_type or "").split(";", 1)[0].strip().lower()
    image_format = SUPPORTED_IMAGE_CONTENT_TYPES.get(normalized)
    if not image_format:
        raise ValueError(f"unsupported image content type: {content_type or 'unknown'}")
    return normalized, image_format


def fetch_line_message_content(message_id: str) -> tuple[bytes, str]:
    channel_access_token = get_secret("LINE_CHANNEL_ACCESS_TOKEN_NAME")
    req = request.Request(
        f"{LINE_CONTENT_API_BASE_URL}/{message_id}/content",
        headers={"Authorization": f"Bearer {channel_access_token}"},
        method="GET",
    )
    with request.urlopen(req, timeout=15) as response:
        return response.read(), response.headers.get("Content-Type", "")


def build_image_object_key(line_event: dict, image_format: str) -> str:
    source = line_event.get("source") or {}
    timestamp_ms = line_event.get("timestamp")
    if timestamp_ms is None:
        timestamp = datetime.now(timezone.utc)
    else:
        timestamp = datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc)
    line_user_id = source.get("userId", "unknown-user")
    webhook_event_id = line_event.get("webhookEventId", "unknown-event")
    message = line_event.get("message") or {}
    message_id = message.get("id", "unknown-message")
    return (
        "line-content/images/"
        f"{line_user_id}/{timestamp:%Y/%m/%d}/{webhook_event_id}-{message_id}.{image_format}"
    )


def upload_image_to_s3(
    *,
    line_event: dict,
    image_bytes: bytes,
    content_type: str,
    image_format: str,
) -> tuple[str, str]:
    bucket_name = get_line_content_bucket_name()
    object_key = build_image_object_key(line_event, image_format)
    source = line_event.get("source") or {}
    message = line_event.get("message") or {}
    s3_client().put_object(
        Bucket=bucket_name,
        Key=object_key,
        Body=image_bytes,
        ContentType=content_type,
        Metadata={
            "line_user_id": source.get("userId", ""),
            "webhook_event_id": line_event.get("webhookEventId", ""),
            "line_message_id": message.get("id", ""),
            "content_type": content_type,
            "uploaded_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    return bucket_name, object_key


def build_image_attachment(
    *,
    line_event: dict,
    s3_bucket: str,
    s3_key: str,
    content_type: str,
) -> dict:
    message = line_event.get("message") or {}
    return {
        "type": "image",
        "s3Bucket": s3_bucket,
        "s3Key": s3_key,
        "mediaType": content_type,
        "lineMessageId": message.get("id", ""),
    }


def process_text_message(
    line_event: dict,
    runtime_session_id: str,
    line_user_id: str,
    *,
    request_id: str,
) -> str:
    message = line_event.get("message") or {}
    text = message.get("text")
    if text is None:
        raise ValueError("text message body is required")
    if is_session_clear_command(text):
        reset_runtime_session(line_event, request_id=request_id)
        return SESSION_CLEAR_REPLY_TEXT
    return invoke_agentcore_runtime(runtime_session_id, line_user_id, text)


def process_image_message(line_event: dict, runtime_session_id: str, line_user_id: str) -> tuple[str, str, str, str]:
    message = line_event.get("message") or {}
    content_provider = message.get("contentProvider") or {}
    provider_type = content_provider.get("type", "")
    if provider_type != "line":
        raise ValueError(f"unsupported image content provider: {provider_type or 'unknown'}")

    message_id = message.get("id")
    if not message_id:
        raise ValueError("image message id is required")

    image_bytes, raw_content_type = fetch_line_message_content(message_id)
    content_type, image_format = normalize_image_content_type(raw_content_type)
    s3_bucket, s3_key = upload_image_to_s3(
        line_event=line_event,
        image_bytes=image_bytes,
        content_type=content_type,
        image_format=image_format,
    )
    reply_text = invoke_agentcore_runtime(
        runtime_session_id,
        line_user_id,
        get_image_analysis_prompt(),
        attachments=[
            build_image_attachment(
                line_event=line_event,
                s3_bucket=s3_bucket,
                s3_key=s3_key,
                content_type=content_type,
            )
        ],
    )
    return reply_text, content_type, s3_bucket, s3_key


def main(event, context):
    request_id = event.get("requestId", context.aws_request_id)
    destination = event.get("destination")
    events = event.get("events") or []
    handled = 0
    reply_attempted = 0
    reply_success = 0

    for line_event in events:
        handled += 1
        webhook_event_id = line_event.get("webhookEventId", "unknown")

        if line_event.get("type") != "message":
            store_incoming_event(request_id, destination, line_event)
            continue

        message = line_event.get("message") or {}
        message_type = message.get("type")
        if message_type not in {"text", "image"}:
            store_incoming_event(request_id, destination, line_event)
            continue

        reply_token = line_event.get("replyToken")
        if not reply_token:
            store_incoming_event(request_id, destination, line_event)
            continue

        reply_attempted += 1
        runtime_session_id = get_runtime_session_id(line_event)
        line_user_id = get_line_user_id(line_event)
        reply_text = get_fallback_reply_text()
        agentcore_success = False
        incoming_content_type = ""
        incoming_s3_bucket = ""
        incoming_s3_key = ""

        try:
            if not runtime_session_id or not line_user_id:
                raise ValueError("LINE userId is required for runtime session")

            if message_type == "text":
                reply_text = process_text_message(
                    line_event,
                    runtime_session_id,
                    line_user_id,
                    request_id=request_id,
                )
            else:
                reply_text, incoming_content_type, incoming_s3_bucket, incoming_s3_key = process_image_message(
                    line_event,
                    runtime_session_id,
                    line_user_id,
                )
            agentcore_success = True
        except Exception:
            logger.exception(
                "AgentCore invocation failed request_id=%s webhook_event_id=%s runtime_session_id=%s message_type=%s",
                request_id,
                webhook_event_id,
                runtime_session_id or "unknown",
                message_type,
            )

        store_incoming_event(
            request_id,
            destination,
            line_event,
            content_type=incoming_content_type,
            s3_bucket=incoming_s3_bucket,
            s3_key=incoming_s3_key,
        )

        try:
            reply_text_message(reply_token, reply_text)
            store_outgoing_event(request_id, destination, line_event, reply_text)
            reply_success += 1
            logger.info(
                "Processed LINE message request_id=%s webhook_event_id=%s runtime_session_id=%s message_type=%s agentcore_success=%s reply_success=%s",
                request_id,
                webhook_event_id,
                runtime_session_id or "unknown",
                message_type,
                agentcore_success,
                True,
            )
        except error.HTTPError as exc:
            response_body = exc.read().decode("utf-8", errors="replace")
            logger.error(
                "LINE reply API failed request_id=%s webhook_event_id=%s runtime_session_id=%s message_type=%s status=%s body=%s",
                request_id,
                webhook_event_id,
                runtime_session_id or "unknown",
                message_type,
                exc.code,
                response_body,
            )
        except error.URLError:
            logger.exception(
                "LINE reply API network error request_id=%s webhook_event_id=%s runtime_session_id=%s message_type=%s",
                request_id,
                webhook_event_id,
                runtime_session_id or "unknown",
                message_type,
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
