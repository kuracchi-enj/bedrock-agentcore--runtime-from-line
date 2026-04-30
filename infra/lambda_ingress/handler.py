import base64
import hashlib
import hmac
import json
import logging
import os

import boto3


logger = logging.getLogger()
logger.setLevel(logging.INFO)
lambda_client = boto3.client("lambda")
secretsmanager = boto3.client("secretsmanager")
_secret_cache = {}


def get_secret(secret_name_env: str) -> str:
    secret_name = os.environ[secret_name_env]
    cached = _secret_cache.get(secret_name)
    if cached is not None:
        return cached

    response = secretsmanager.get_secret_value(SecretId=secret_name)
    secret_value = response["SecretString"]
    _secret_cache[secret_name] = secret_value
    return secret_value


def is_valid_signature(body: str, signature: str) -> bool:
    channel_secret = get_secret("LINE_CHANNEL_SECRET_NAME")
    digest = hmac.new(
        channel_secret.encode("utf-8"),
        body.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    expected_signature = base64.b64encode(digest).decode("utf-8")
    return hmac.compare_digest(expected_signature, signature)


def summarize_events(events: list[dict]) -> list[dict]:
    summarized = []
    for line_event in events:
        message = line_event.get("message") or {}
        source = line_event.get("source") or {}
        summarized.append(
            {
                "webhookEventId": line_event.get("webhookEventId"),
                "type": line_event.get("type"),
                "messageType": message.get("type"),
                "sourceType": source.get("type"),
                "timestamp": line_event.get("timestamp"),
            }
        )
    return summarized


def invoke_processor(payload: dict) -> dict:
    response = lambda_client.invoke(
        FunctionName=os.environ["PROCESSOR_FUNCTION_NAME"],
        InvocationType="RequestResponse",
        Payload=json.dumps(payload).encode("utf-8"),
    )
    response_payload = response["Payload"].read().decode("utf-8")
    if response.get("FunctionError"):
        raise RuntimeError(response_payload or "processor lambda failed")
    if not response_payload:
        return {}
    return json.loads(response_payload)


def main(event, context):
    headers = event.get("headers") or {}
    signature = headers.get("x-line-signature") or headers.get("X-Line-Signature")
    body = event.get("body") or ""

    if not signature:
        logger.warning(
            "Rejected LINE webhook request: missing signature request_id=%s",
            context.aws_request_id,
        )
        return {
            "statusCode": 401,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"message": "missing x-line-signature"}),
        }

    if not is_valid_signature(body, signature):
        logger.warning(
            "Rejected LINE webhook request: invalid signature request_id=%s",
            context.aws_request_id,
        )
        return {
            "statusCode": 401,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"message": "invalid signature"}),
        }

    payload = json.loads(body)
    events = payload.get("events", [])
    processor_payload = {
        "requestId": context.aws_request_id,
        "destination": payload.get("destination"),
        "events": events,
    }

    try:
        processor_response = invoke_processor(processor_payload)
        logger.info(
            "Delegated LINE webhook request_id=%s event_count=%s processor_response=%s events=%s",
            context.aws_request_id,
            len(events),
            json.dumps(processor_response),
            json.dumps(summarize_events(events)),
        )
    except Exception:
        logger.exception(
            "Failed to invoke LINE processor request_id=%s event_count=%s events=%s",
            context.aws_request_id,
            len(events),
            json.dumps(summarize_events(events)),
        )

    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps({"message": "ok"}),
    }
