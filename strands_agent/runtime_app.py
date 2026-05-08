from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone

import boto3
from bedrock_agentcore.runtime import BedrockAgentCoreApp

from strands_agent.agent import create_agent, extract_text, get_app_name


logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

app = BedrockAgentCoreApp()

MAX_IMAGE_BYTES = 3_932_160
SUPPORTED_IMAGE_MEDIA_TYPES = {
    "image/jpeg": "jpeg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
}
SUPPORTED_MEMORY_ROLES = {"user", "assistant", "tool"}
_s3_client = None
_memory_client = None
MEMORY_IDENTIFIER_PATTERN = re.compile(r"[^a-zA-Z0-9-_]")


def is_memory_debug_enabled() -> bool:
    return os.environ.get("AGENTCORE_MEMORY_DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}


def emit_debug(event: str, **fields) -> None:
    if not is_memory_debug_enabled():
        return
    payload = {"event": event, **fields}
    logger.info("agentcore_memory_debug %s", payload)
    print(f"agentcore_memory_debug {payload}", flush=True)

def log_memory_failure(
    *,
    event: str,
    exc: Exception,
    session_id: str,
    request_id: str,
    actor_id: str,
) -> None:
    logger.exception(
        "agentcore_memory_%s session_id=%s request_id=%s actor_id=%s",
        event,
        session_id,
        request_id,
        actor_id,
        exc_info=exc,
    )
    emit_debug(
        event,
        session_id=session_id,
        request_id=request_id,
        actor_id=actor_id,
        error_type=type(exc).__name__,
        error_message=str(exc),
    )


def s3_client():
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


def memory_client():
    global _memory_client
    if _memory_client is None:
        _memory_client = boto3.client("bedrock-agentcore", region_name=get_memory_region())
    return _memory_client


def get_memory_region() -> str:
    return (
        os.environ.get("AGENTCORE_MEMORY_REGION")
        or os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or "us-east-1"
    )


def get_memory_id() -> str:
    return os.environ.get("AGENTCORE_MEMORY_ID", "").strip()


def get_memory_max_events() -> int:
    raw_value = os.environ.get("AGENTCORE_MEMORY_MAX_EVENTS", "10").strip()
    try:
        parsed = int(raw_value)
    except ValueError:
        return 10
    return max(1, min(parsed, 50))


def build_actor_id(provider_type: str | None, provider_user_id: str | None) -> str | None:
    normalized_provider_type = (provider_type or "").strip().lower()
    normalized_provider_user_id = (provider_user_id or "").strip()
    if not normalized_provider_type or not normalized_provider_user_id:
        return None
    return f"{normalized_provider_type}:{normalized_provider_user_id}"


def normalize_memory_identifier(value: str | None, *, fallback_prefix: str) -> str | None:
    normalized = (value or "").strip()
    if not normalized:
        return None
    normalized = MEMORY_IDENTIFIER_PATTERN.sub("-", normalized)
    if not normalized:
        return None
    if not normalized[0].isalnum():
        normalized = f"{fallback_prefix}-{normalized}"
    return normalized


def build_memory_session_id(runtime_session_id: str | None) -> str | None:
    return normalize_memory_identifier(runtime_session_id, fallback_prefix="session")


def build_memory_actor_id(actor_id: str | None) -> str | None:
    return normalize_memory_identifier(actor_id, fallback_prefix="actor")


def normalize_image_media_type(media_type: str | None) -> tuple[str, str]:
    normalized = (media_type or "").split(";", 1)[0].strip().lower()
    image_format = SUPPORTED_IMAGE_MEDIA_TYPES.get(normalized)
    if not image_format:
        raise ValueError(f"unsupported image media type: {media_type or 'unknown'}")
    return normalized, image_format


def load_image_block(attachment: dict) -> dict:
    media_type, image_format = normalize_image_media_type(attachment.get("mediaType"))
    response = s3_client().get_object(
        Bucket=attachment["s3Bucket"],
        Key=attachment["s3Key"],
    )
    image_bytes = response["Body"].read()
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("image is too large to analyze")
    return {
        "image": {
            "format": image_format,
            "source": {"bytes": image_bytes},
        }
    }


def build_agent_input(prompt: str, attachments: list[dict]) -> str | list[dict]:
    if not attachments:
        return prompt

    content: list[dict] = [{"text": prompt}]
    for attachment in attachments:
        attachment_type = attachment.get("type")
        if attachment_type != "image":
            raise ValueError(f"unsupported attachment type: {attachment_type or 'unknown'}")
        content.append(load_image_block(attachment))
    return [{"role": "user", "content": content}]


def build_runtime_error_message(exc: Exception) -> str:
    message = str(exc).strip().lower()
    if "too large" in message:
        return "画像サイズが大きすぎるため解析できませんでした。3.75MB以下の画像で試してください。"
    if "unsupported image media type" in message:
        return "この画像形式にはまだ対応していません。JPEG、PNG、GIF、WebP の画像で試してください。"
    if "unsupported attachment type" in message:
        return "この添付形式にはまだ対応していません。"
    return "画像を解析できませんでした。"


def should_use_memory(*, runtime_session_id: str | None, actor_id: str | None) -> bool:
    return bool(get_memory_id() and (runtime_session_id or "").strip() and actor_id)


def sort_events(events: list[dict]) -> list[dict]:
    return sorted(
        events,
        key=lambda item: (
            item.get("eventTimestamp") or datetime.min.replace(tzinfo=timezone.utc),
            item.get("eventId", ""),
        ),
    )


def convert_memory_events_to_messages(events: list[dict]) -> list[dict]:
    messages: list[dict] = []
    for event in sort_events(events):
        for item in event.get("payload", []):
            conversational = item.get("conversational")
            if not isinstance(conversational, dict):
                continue
            role = str(conversational.get("role", "")).strip().lower()
            if role not in SUPPORTED_MEMORY_ROLES:
                continue
            content = conversational.get("content") or {}
            text = content.get("text")
            if not isinstance(text, str):
                continue
            normalized_text = text.strip()
            if not normalized_text:
                continue
            messages.append(
                {
                    "role": role,
                    "content": [{"text": normalized_text}],
                }
            )
    return messages


def load_conversation_history(
    *,
    memory_session_id: str,
    memory_actor_id: str,
) -> list[dict]:
    response = memory_client().list_events(
        memoryId=get_memory_id(),
        actorId=memory_actor_id,
        sessionId=memory_session_id,
        includePayloads=True,
        maxResults=get_memory_max_events(),
    )
    events = response.get("events") or []
    messages = convert_memory_events_to_messages(events)
    logger.info(
        "agentcore_memory_history_loaded session_id=%s actor_id=%s event_count=%s message_count=%s",
        memory_session_id,
        memory_actor_id,
        len(events),
        len(messages),
    )
    emit_debug(
        "history_loaded",
        session_id=memory_session_id,
        actor_id=memory_actor_id,
        event_count=len(events),
        message_count=len(messages),
    )
    return messages


def save_conversation_event(
    *,
    memory_session_id: str,
    memory_actor_id: str,
    role: str,
    text: str,
) -> None:
    normalized_text = text.strip()
    if not normalized_text:
        return
    memory_client().create_event(
        memoryId=get_memory_id(),
        actorId=memory_actor_id,
        sessionId=memory_session_id,
        eventTimestamp=datetime.now(timezone.utc),
        payload=[
            {
                "conversational": {
                    "content": {"text": normalized_text},
                    "role": role,
                }
            }
        ],
    )
    emit_debug(
        "conversation_event_saved",
        session_id=memory_session_id,
        actor_id=memory_actor_id,
        role=role,
        text_length=len(normalized_text),
    )


def build_runtime_identity(payload: dict) -> tuple[str | None, str | None]:
    identity = payload.get("identity")
    if not isinstance(identity, dict):
        return None, None
    return identity.get("providerType"), identity.get("providerUserId")


def get_runtime_session_details(payload: dict, context) -> tuple[str | None, str]:
    context_session_id = getattr(context, "session_id", None)
    if isinstance(context_session_id, str) and context_session_id.strip():
        return context_session_id.strip(), "context.session_id"

    legacy_context_session_id = getattr(context, "runtime_session_id", None)
    if isinstance(legacy_context_session_id, str) and legacy_context_session_id.strip():
        return legacy_context_session_id.strip(), "context.runtime_session_id"

    payload_session_id = str(payload.get("runtimeSessionId", "")).strip() if isinstance(payload, dict) else ""
    if payload_session_id:
        return payload_session_id, "payload.runtimeSessionId"

    payload_client_session_id = str(payload.get("clientSessionId", "")).strip() if isinstance(payload, dict) else ""
    if payload_client_session_id:
        return payload_client_session_id, "payload.clientSessionId"

    return None, "missing"


@app.entrypoint
def invoke_agent(payload, context):
    prompt = ""
    provider_type = None
    provider_user_id = None
    attachments: list[dict] = []
    if isinstance(payload, dict):
        prompt = str(payload.get("prompt", "")).strip()
        provider_type, provider_user_id = build_runtime_identity(payload)
        payload_attachments = payload.get("attachments")
        if isinstance(payload_attachments, list):
            attachments = [item for item in payload_attachments if isinstance(item, dict)]

    if not prompt:
        return {
            "appName": get_app_name(),
            "message": "prompt is required",
        }

    runtime_session_id, session_source = get_runtime_session_details(
        payload if isinstance(payload, dict) else {},
        context,
    )
    request_id = getattr(context, "request_id", "unknown")
    actor_id = build_actor_id(provider_type, provider_user_id)
    memory_session_id = build_memory_session_id(runtime_session_id)
    memory_actor_id = build_memory_actor_id(actor_id)
    memory_enabled = should_use_memory(runtime_session_id=memory_session_id, actor_id=memory_actor_id)

    logger.info(
        "agentcore_invocation session_id=%s request_id=%s has_prompt=%s attachment_count=%s memory_enabled=%s",
        runtime_session_id or "unknown",
        request_id,
        True,
        len(attachments),
        memory_enabled,
    )
    emit_debug(
        "invocation_started",
        session_id=runtime_session_id or "unknown",
        request_id=request_id,
        session_source=session_source,
        memory_enabled=memory_enabled,
        memory_id_present=bool(get_memory_id()),
        actor_id=actor_id or "",
        memory_actor_id=memory_actor_id or "",
        memory_session_id=memory_session_id or "",
        context_session_id=getattr(context, "session_id", "") or "",
        context_runtime_session_id=getattr(context, "runtime_session_id", "") or "",
        payload_runtime_session_id=str(payload.get("runtimeSessionId", "")).strip() if isinstance(payload, dict) else "",
        payload_client_session_id=str(payload.get("clientSessionId", "")).strip() if isinstance(payload, dict) else "",
    )

    try:
        agent_input = build_agent_input(prompt, attachments)
        agent = create_agent(
            provider_type=provider_type,
            provider_user_id=provider_user_id,
        )

        if memory_enabled:
            try:
                history_messages = load_conversation_history(
                    memory_session_id=memory_session_id,
                    memory_actor_id=memory_actor_id,
                )
                if history_messages:
                    agent.messages = history_messages
                emit_debug(
                    "history_attached",
                    session_id=memory_session_id,
                    request_id=request_id,
                    actor_id=memory_actor_id,
                    history_messages=len(history_messages),
                )
            except Exception as exc:
                log_memory_failure(
                    event="history_load_failed",
                    exc=exc,
                    session_id=memory_session_id or runtime_session_id or "unknown",
                    request_id=request_id,
                    actor_id=memory_actor_id or actor_id or "unknown",
                )

        response = agent(agent_input)
        text = extract_text(response)

        if memory_enabled:
            try:
                save_conversation_event(
                    memory_session_id=memory_session_id,
                    memory_actor_id=memory_actor_id,
                    role="USER",
                    text=prompt,
                )
                save_conversation_event(
                    memory_session_id=memory_session_id,
                    memory_actor_id=memory_actor_id,
                    role="ASSISTANT",
                    text=text,
                )
                logger.info(
                    "agentcore_memory_conversation_saved session_id=%s request_id=%s actor_id=%s",
                    memory_session_id,
                    request_id,
                    memory_actor_id,
                )
                emit_debug(
                    "conversation_saved",
                    session_id=memory_session_id,
                    request_id=request_id,
                    actor_id=memory_actor_id,
                    saved_events=2,
                )
            except Exception as exc:
                log_memory_failure(
                    event="conversation_save_failed",
                    exc=exc,
                    session_id=memory_session_id or runtime_session_id or "unknown",
                    request_id=request_id,
                    actor_id=memory_actor_id or actor_id or "unknown",
                )
    except Exception as exc:
        logger.exception(
            "agentcore_multimodal_invocation_failed session_id=%s request_id=%s",
            runtime_session_id or "unknown",
            request_id,
        )
        text = build_runtime_error_message(exc)

    return {
        "appName": get_app_name(),
        "message": text,
    }


def main() -> None:
    app.run()


if __name__ == "__main__":
    main()
