import importlib.util
import sys
import unittest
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
        self.runtime_app._s3_client = None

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

        def fake_create_agent(**kwargs):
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

        self.assertEqual(response["message"], "done")
        self.assertEqual(received_inputs[0][0]["role"], "user")
        self.assertEqual(received_inputs[0][0]["content"][1]["image"]["format"], "jpeg")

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


if __name__ == "__main__":
    unittest.main()
