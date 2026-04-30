# Strands Agent + AgentCore Runtime

## Local chat

```bash
export AWS_REGION=us-east-1
export BEDROCK_MODEL_ID=jp.anthropic.claude-sonnet-4-6
printf '今日やることを3つに整理して' | python -m strands_agent.local_chat
```

## Docker

```bash
docker build --platform linux/arm64 -t life-os-agent:latest -f strands_agent/Dockerfile strands_agent
docker run --rm -p 8080:8080 \
  -e AWS_REGION=us-east-1 \
  -e BEDROCK_MODEL_ID=jp.anthropic.claude-sonnet-4-6 \
  life-os-agent:latest
```

## CDK publish

`cdk deploy` will build and publish the container image automatically via `DockerImageAsset`.

```bash
cdk deploy
```
