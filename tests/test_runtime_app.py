import importlib.util
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace


MODULE_PATH = Path(__file__).resolve().parents[1] / "strands_agent" / "runtime_app.py"


class FakeBody:
    def __init__(self, payload: bytes):
        self.payload = payload

    def read(self):
        return self.payload


class FakeS3:
    def __init__(self, payload: bytes):
        self.payload = payload
        self.requests = []

    def get_object(self, **kwargs):
        self.requests.append(kwargs)
        return {"Body": FakeBody(self.payload)}


class FakeMemoryClient:
    def __init__(self, events=None):
        self.events = events or []
        self.list_requests = []
        self.create_requests = []

    def list_events(self, **kwargs):
        self.list_requests.append(kwargs)
        return {"events": list(self.events)}

    def create_event(self, **kwargs):
        self.create_requests.append(kwargs)
        return {"event": {"eventId": "evt-1"}}


class RuntimeAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fake_bedrock_agentcore_runtime = ModuleType("bedrock_agentcore.runtime")

        class FakeBedrockAgentCoreApp:
            def entrypoint(self, func):
                return func

            def run(self):
                return None

        fake_bedrock_agentcore_runtime.BedrockAgentCoreApp = FakeBedrockAgentCoreApp
        cls.fake_modules = {
            "bedrock_agentcore.runtime": fake_bedrock_agentcore_runtime,
        }

        fake_boto3 = ModuleType("boto3")
        fake_boto3.client = lambda *args, **kwargs: None

        fake_agent_module = ModuleType("strands_agent.agent")
        fake_agent_module.create_agent = lambda **kwargs: None
        fake_agent_module.extract_text = lambda response: str(response)
        fake_agent_module.get_app_name = lambda: "life-os-japanese-assistant"

        originals = {
            "bedrock_agentcore.runtime": sys.modules.get("bedrock_agentcore.runtime"),
            "boto3": sys.modules.get("boto3"),
            "strands_agent.agent": sys.modules.get("strands_agent.agent"),
        }
        sys.modules["bedrock_agentcore.runtime"] = fake_bedrock_agentcore_runtime
        sys.modules["boto3"] = fake_boto3
        sys.modules["strands_agent.agent"] = fake_agent_module

        spec = importlib.util.spec_from_file_location("runtime_app_module", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        finally:
            for name, original in originals.items():
                if original is None:
                    del sys.modules[name]
                else:
                    sys.modules[name] = original
        cls.runtime_app = module

    def setUp(self):
        for name, module in self.fake_modules.items():
            sys.modules[name] = module
        self.runtime_app._s3_client = None
        self.runtime_app._memory_client = None
        self.runtime_app.os.environ.pop("AGENTCORE_MEMORY_ID", None)
        self.runtime_app.os.environ.pop("AGENTCORE_MEMORY_REGION", None)
        self.runtime_app.os.environ.pop("AGENTCORE_MEMORY_MAX_EVENTS", None)
        self.runtime_app.os.environ.pop("AGENTCORE_MEMORY_DEBUG", None)
        self.runtime_app.os.environ.pop("AWS_REGION", None)

    def test_build_agent_input_with_image_attachment_loads_s3_bytes(self):
        fake_s3 = FakeS3(b"png-bytes")
        self.runtime_app._s3_client = fake_s3

        agent_input = self.runtime_app.build_agent_input(
            "analyze image",
            [
                {
                    "type": "image",
                    "s3Bucket": "line-content-bucket",
                    "s3Key": "line-content/images/U123/test.png",
                    "mediaType": "image/png",
                    "lineMessageId": "msg-1",
                }
            ],
        )

        self.assertEqual(fake_s3.requests[0], {"Bucket": "line-content-bucket", "Key": "line-content/images/U123/test.png"})
        self.assertEqual(agent_input[0]["role"], "user")
        self.assertEqual(agent_input[0]["content"][0], {"text": "analyze image"})
        self.assertEqual(agent_input[0]["content"][1]["image"]["format"], "png")
        self.assertEqual(agent_input[0]["content"][1]["image"]["source"]["bytes"], b"png-bytes")

    def test_invoke_agent_uses_multimodal_input(self):
        fake_s3 = FakeS3(b"jpeg-bytes")
        self.runtime_app._s3_client = fake_s3
        received_inputs = []
        received_kwargs = []

        def fake_create_agent(**kwargs):
            received_kwargs.append(kwargs)

            def agent(agent_input):
                received_inputs.append(agent_input)
                return SimpleNamespace(message={"content": [{"text": "done"}]})

            return agent

        self.runtime_app.create_agent = fake_create_agent
        self.runtime_app.extract_text = lambda response: response.message["content"][0]["text"]

        response = self.runtime_app.invoke_agent(
            {
                "prompt": "analyze image",
                "identity": {"providerType": "line", "providerUserId": "U123"},
                "attachments": [
                    {
                        "type": "image",
                        "s3Bucket": "line-content-bucket",
                        "s3Key": "images/test.jpeg",
                        "mediaType": "image/jpeg",
                        "lineMessageId": "msg-1",
                    }
                ],
            },
            SimpleNamespace(runtime_session_id="session-1", request_id="req-1"),
        )

        self.assertTrue(response["message"].startswith("done"))
        self.assertEqual(received_inputs[0][0]["role"], "user")
        self.assertEqual(received_inputs[0][0]["content"][1]["image"]["format"], "jpeg")
        self.assertNotIn("session_manager", received_kwargs[0])

    def test_invoke_agent_loads_history_and_saves_events_when_memory_is_configured(self):
        received_kwargs = []
        received_inputs = []
        created_agents = []
        fake_memory = FakeMemoryClient(
            events=[
                {
                    "eventTimestamp": datetime(2026, 5, 8, 1, 0, tzinfo=timezone.utc),
                    "payload": [
                        {
                            "conversational": {
                                "role": "USER",
                                "content": {"text": "前の質問です"},
                            }
                        }
                    ],
                },
                {
                    "eventTimestamp": datetime(2026, 5, 8, 1, 1, tzinfo=timezone.utc),
                    "payload": [
                        {
                            "conversational": {
                                "role": "ASSISTANT",
                                "content": {"text": "前の回答です"},
                            }
                        }
                    ],
                },
            ]
        )

        def fake_create_agent(**kwargs):
            received_kwargs.append(kwargs)

            class FakeAgent:
                def __init__(self):
                    self.messages = []

                def __call__(self, agent_input):
                    received_inputs.append(agent_input)
                    return SimpleNamespace(message={"content": [{"text": "done"}]})

            agent = FakeAgent()
            created_agents.append(agent)
            return agent

        self.runtime_app.os.environ["AGENTCORE_MEMORY_ID"] = "memory-123"
        self.runtime_app.os.environ["AGENTCORE_MEMORY_REGION"] = "ap-northeast-1"
        self.runtime_app.os.environ["AGENTCORE_MEMORY_MAX_EVENTS"] = "5"
        self.runtime_app._memory_client = fake_memory
        self.runtime_app.create_agent = fake_create_agent
        self.runtime_app.extract_text = lambda response: response.message["content"][0]["text"]

        response = self.runtime_app.invoke_agent(
            {
                "prompt": "confirm delete",
                "runtimeSessionId": "session-42",
                "identity": {"providerType": "line", "providerUserId": "U123"},
            },
            SimpleNamespace(session_id="session-42", runtime_session_id="legacy-session-42", request_id="req-1"),
        )

        self.assertTrue(response["message"].startswith("done"))
        self.assertEqual(
            fake_memory.list_requests[0],
            {
                "memoryId": "memory-123",
                "actorId": "line-U123",
                "sessionId": "session-42",
                "includePayloads": True,
                "maxResults": 5,
            },
        )
        self.assertEqual(
            created_agents[0].messages,
            [
                {"role": "user", "content": [{"text": "前の質問です"}]},
                {"role": "assistant", "content": [{"text": "前の回答です"}]},
            ],
        )
        self.assertEqual(received_inputs[0], "confirm delete")
        self.assertEqual(
            received_kwargs[0],
            {
                "provider_type": "line",
                "provider_user_id": "U123",
            },
        )
        self.assertEqual(
            fake_memory.create_requests[0]["payload"][0]["conversational"]["content"]["text"],
            "confirm delete",
        )
        self.assertEqual(
            fake_memory.create_requests[1]["payload"][0]["conversational"]["content"]["text"],
            "done",
        )
        self.assertEqual(response["message"], "done")

    def test_memory_identifiers_are_sanitized_for_agentcore_memory_api(self):
        self.assertEqual(
            self.runtime_app.build_memory_session_id("Ub31bf9b4c972113bf5c902b9b715e14b:v7"),
            "Ub31bf9b4c972113bf5c902b9b715e14b-v7",
        )
        self.assertEqual(
            self.runtime_app.build_memory_actor_id("line:Ub31bf9b4c972113bf5c902b9b715e14b"),
            "line-Ub31bf9b4c972113bf5c902b9b715e14b",
        )

    def test_invoke_agent_returns_error_text_when_image_is_too_large(self):
        self.runtime_app._s3_client = FakeS3(b"x" * (self.runtime_app.MAX_IMAGE_BYTES + 1))
        self.runtime_app.create_agent = lambda **kwargs: None

        response = self.runtime_app.invoke_agent(
            {
                "prompt": "analyze image",
                "attachments": [
                    {
                        "type": "image",
                        "s3Bucket": "line-content-bucket",
                        "s3Key": "images/test.jpeg",
                        "mediaType": "image/jpeg",
                    }
                ],
            },
            SimpleNamespace(runtime_session_id="session-1", request_id="req-1"),
        )

        self.assertIn("3.75MB", response["message"])

    def test_get_runtime_session_details_prefers_context_session_id(self):
        session_id, source = self.runtime_app.get_runtime_session_details(
            {"runtimeSessionId": "payload-session", "clientSessionId": "client-session"},
            SimpleNamespace(session_id="context-session", runtime_session_id="legacy-session"),
        )

        self.assertEqual(session_id, "context-session")
        self.assertEqual(source, "context.session_id")

    def test_convert_memory_events_to_messages_sorts_by_timestamp(self):
        messages = self.runtime_app.convert_memory_events_to_messages(
            [
                {
                    "eventTimestamp": datetime(2026, 5, 8, 1, 1, tzinfo=timezone.utc),
                    "payload": [
                        {"conversational": {"role": "ASSISTANT", "content": {"text": "later"}}}
                    ],
                },
                {
                    "eventTimestamp": datetime(2026, 5, 8, 1, 0, tzinfo=timezone.utc),
                    "payload": [
                        {"conversational": {"role": "USER", "content": {"text": "first"}}}
                    ],
                },
            ]
        )

        self.assertEqual(
            messages,
            [
                {"role": "user", "content": [{"text": "first"}]},
                {"role": "assistant", "content": [{"text": "later"}]},
            ],
        )


if __name__ == "__main__":
    unittest.main()
