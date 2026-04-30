import os

import boto3
from strands import Agent
from strands.models import BedrockModel


DEFAULT_AWS_REGION = "us-east-1"
DEFAULT_MODEL_ID = "jp.anthropic.claude-sonnet-4-6"
DEFAULT_APP_NAME = "life-os-japanese-assistant"
DEFAULT_SYSTEM_PROMPT = """あなたは生活OS向けの日本語アシスタントです。

ユーザーの日常会話に日本語で簡潔かつ自然に応答してください。
家計、予定、健康、買い物、タスク整理など幅広い生活相談を扱えますが、
このバージョンでは外部ツールや外部データ参照は使いません。
わからないことは断定せず、必要なら確認質問を1つだけ返してください。"""


def get_region() -> str:
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or DEFAULT_AWS_REGION


def get_model_id() -> str:
    return os.environ.get("BEDROCK_MODEL_ID", DEFAULT_MODEL_ID)


def get_app_name() -> str:
    return os.environ.get("AGENT_APP_NAME", DEFAULT_APP_NAME)


def get_system_prompt() -> str:
    return os.environ.get("AGENT_SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT)


def create_agent() -> Agent:
    session = boto3.session.Session(region_name=get_region())
    model = BedrockModel(
        model_id=get_model_id(),
        boto_session=session,
    )
    return Agent(
        model=model,
        system_prompt=get_system_prompt(),
        callback_handler=None,
    )


def extract_text(response) -> str:
    message = getattr(response, "message", None)
    if not isinstance(message, dict):
        return str(response)

    content = message.get("content") or []
    texts: list[str] = []
    seen: set[str] = set()
    for item in content:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not text:
            continue
        normalized = text.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        texts.append(normalized)

    if texts:
        return "\n".join(texts).strip()
    return str(response)
