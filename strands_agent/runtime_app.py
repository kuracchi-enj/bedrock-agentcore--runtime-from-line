from __future__ import annotations

import logging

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
_s3_client = None


def s3_client():
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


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


@app.entrypoint
def invoke_agent(payload, context):
    prompt = ""
    provider_type = None
    provider_user_id = None
    attachments: list[dict] = []
    if isinstance(payload, dict):
        prompt = str(payload.get("prompt", "")).strip()
        identity = payload.get("identity")
        if isinstance(identity, dict):
            provider_type = identity.get("providerType")
            provider_user_id = identity.get("providerUserId")
        payload_attachments = payload.get("attachments")
        if isinstance(payload_attachments, list):
            attachments = [item for item in payload_attachments if isinstance(item, dict)]

    if not prompt:
        return {
            "appName": get_app_name(),
            "message": "prompt is required",
        }

    logger.info(
        "agentcore_invocation session_id=%s request_id=%s has_prompt=%s attachment_count=%s",
        getattr(context, "runtime_session_id", "unknown"),
        getattr(context, "request_id", "unknown"),
        True,
        len(attachments),
    )

    try:
        agent_input = build_agent_input(prompt, attachments)
        agent = create_agent(
            provider_type=provider_type,
            provider_user_id=provider_user_id,
        )
        response = agent(agent_input)
        text = extract_text(response)
    except Exception as exc:
        logger.exception(
            "agentcore_multimodal_invocation_failed session_id=%s request_id=%s",
            getattr(context, "runtime_session_id", "unknown"),
            getattr(context, "request_id", "unknown"),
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
