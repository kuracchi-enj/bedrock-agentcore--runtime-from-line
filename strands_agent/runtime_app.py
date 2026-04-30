import logging

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from strands_agent.agent import create_agent, extract_text, get_app_name


logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

app = BedrockAgentCoreApp()
agent = create_agent()


@app.entrypoint
def invoke_agent(payload, context):
    prompt = ""
    if isinstance(payload, dict):
        prompt = str(payload.get("prompt", "")).strip()

    if not prompt:
        return {
            "appName": get_app_name(),
            "message": "prompt is required",
        }

    logger.info(
        "agentcore_invocation session_id=%s request_id=%s has_prompt=%s",
        getattr(context, "runtime_session_id", "unknown"),
        getattr(context, "request_id", "unknown"),
        True,
    )

    response = agent(prompt)
    text = extract_text(response)
    return {
        "appName": get_app_name(),
        "message": text,
    }


def main() -> None:
    app.run()


if __name__ == "__main__":
    main()
