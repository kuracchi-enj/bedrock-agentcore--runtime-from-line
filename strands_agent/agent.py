import os
    from pathlib import Path

    import boto3
    from strands import Agent, AgentSkills
    from strands.models import BedrockModel

    from strands_agent.finance_tools import build_finance_tools
    from strands_agent.schedule_tools import build_schedule_tools
    from strands_agent.task_tools import build_task_tools
    from strands_agent.time_tools import build_time_tools
    from strands_agent.website_tools import build_website_tools


    DEFAULT_AWS_REGION = 'us-east-1'
    DEFAULT_MODEL_ID = 'jp.anthropic.claude-sonnet-4-6'
    DEFAULT_APP_NAME = 'life-os-japanese-assistant'
    DEFAULT_SYSTEM_PROMPT = """あなたは生活OS向けの日本語アシスタントです。

    ユーザーの日常会話に日本語で簡潔かつ自然に応答してください。
    テキストだけでなく画像の内容も読み取り、
    家計、予定、健康、買い物、タスク整理、Webサイト更新相談など幅広い生活相談を扱えますが、
    タスク管理、家計簿管理、スケジュール管理、Webサイト更新が必要な場合は利用可能な skill と tool を使ってください。
    画像から金額・店名・日時が明確なら家計簿管理を優先し、
    やること・締切が明確ならタスク管理を優先し、
    予定や日時付きのイベントならスケジュール管理を優先してください。
    Webサイト更新依頼では raw HTML/CSS を直接書き換えず、利用可能な website skill と tool で定型項目だけを扱ってください。
    今日、明日、来週、今月など相対的な日時を扱う前には、利用可能なら現在日時取得 tool を使って基準日を確認してください。
    わからないことは断定せず、必要なら確認質問を1つだけ返してください。"""


    def get_region() -> str:
        return os.environ.get('AWS_REGION') or os.environ.get('AWS_DEFAULT_REGION') or DEFAULT_AWS_REGION


    def get_model_id() -> str:
        return os.environ.get('BEDROCK_MODEL_ID', DEFAULT_MODEL_ID)


    def get_app_name() -> str:
        return os.environ.get('AGENT_APP_NAME', DEFAULT_APP_NAME)


    def get_system_prompt() -> str:
        return os.environ.get('AGENT_SYSTEM_PROMPT', DEFAULT_SYSTEM_PROMPT)


    def skills_dir() -> str:
        return str(Path(__file__).resolve().parent / 'skills')


    def create_agent(
        *,
        provider_type: str | None = None,
        provider_user_id: str | None = None,
    ) -> Agent:
        session = boto3.session.Session(region_name=get_region())
        model = BedrockModel(
            model_id=get_model_id(),
            boto_session=session,
        )
        task_tools = build_task_tools(provider_type, provider_user_id)
        finance_tools = build_finance_tools(provider_type, provider_user_id)
        schedule_tools = build_schedule_tools(provider_type, provider_user_id)
        website_tools = build_website_tools(provider_type, provider_user_id)
        time_tools = build_time_tools()
        available_tools = [*task_tools, *finance_tools, *schedule_tools, *website_tools, *time_tools]
        plugins = [AgentSkills(skills=skills_dir())] if available_tools else []
        return Agent(
            model=model,
            tools=available_tools,
            system_prompt=get_system_prompt(),
            callback_handler=None,
            plugins=plugins,
        )


    def extract_text(response) -> str:
        message = getattr(response, 'message', None)
        if not isinstance(message, dict):
            return str(response)

        content = message.get('content') or []
        texts: list[str] = []
        seen: set[str] = set()
        for item in content:
            if not isinstance(item, dict):
                continue
            text = item.get('text')
            if not text:
                continue
            normalized = text.strip()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            texts.append(normalized)

        if texts:
            return '
'.join(texts).strip()
        return str(response)
