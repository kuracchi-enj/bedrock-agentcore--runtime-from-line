import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "infra" / "lambda_processor" / "handler.py"


class FakeTable:
    def __init__(self):
        self.items = []

    def put_item(self, Item):
        self.items.append(Item)


class FakeResponseBody:
    def __init__(self, payload: str):
        self.payload = payload

    def read(self):
        return self.payload.encode("utf-8")


class FakeLineResponse:
    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class LambdaProcessorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("lambda_processor_handler", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        fake_boto3 = ModuleType("boto3")
        fake_boto3.resource = lambda *args, **kwargs: None
        fake_boto3.client = lambda *args, **kwargs: None
        original_boto3 = sys.modules.get("boto3")
        sys.modules["boto3"] = fake_boto3
        try:
            spec.loader.exec_module(module)
        finally:
            if original_boto3 is None:
                del sys.modules["boto3"]
            else:
                sys.modules["boto3"] = original_boto3
        cls.handler = module

    def setUp(self):
        os.environ["CONVERSATION_TABLE_NAME"] = "line-conversation-events"
        os.environ["LINE_CHANNEL_ACCESS_TOKEN_NAME"] = "line-token"
        os.environ["AGENTCORE_RUNTIME_ARN"] = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/test"
        os.environ["AGENTCORE_AWS_REGION"] = "us-east-1"
        os.environ["AGENTCORE_FALLBACK_REPLY_TEXT"] = "fallback"
        os.environ["AGENTCORE_SESSION_NAMESPACE"] = "v2"

        self.table = FakeTable()
        self.line_replies = []
        self.agentcore_payloads = []

        self.handler._secret_cache.clear()
        self.handler.agentcore = None
        self.handler.table = lambda: self.table
        self.handler.get_secret = lambda _: "token"

    def build_event(self, text="こんにちは", user_id="U123"):
        return {
            "requestId": "req-1",
            "destination": "dest-1",
            "events": [
                {
                    "type": "message",
                    "replyToken": "reply-1",
                    "timestamp": 1714471200000,
                    "webhookEventId": "event-1",
                    "source": {"type": "user", "userId": user_id},
                    "message": {"type": "text", "text": text},
                }
            ],
        }

    def test_text_message_uses_agentcore_response_and_stores_events(self):
        def fake_agentcore_client():
            class Client:
                def invoke_agent_runtime(_, **kwargs):
                    self.agentcore_payloads.append(kwargs)
                    return {
                        "statusCode": 200,
                        "response": FakeResponseBody(json.dumps({"message": "Agent response"})),
                    }

            return Client()

        def fake_urlopen(req, timeout):
            self.line_replies.append(json.loads(req.data.decode("utf-8")))
            return FakeLineResponse()

        self.handler.agentcore_client = fake_agentcore_client

        with patch.object(self.handler.request, "urlopen", side_effect=fake_urlopen):
            response = self.handler.main(self.build_event(), SimpleNamespace(aws_request_id="ctx-1"))

        self.assertEqual(response["reply_status"], "success")
        self.assertEqual(len(self.agentcore_payloads), 1)
        self.assertEqual(self.agentcore_payloads[0]["runtimeSessionId"], "U123:v2")
        self.assertEqual(
            json.loads(self.agentcore_payloads[0]["payload"].decode("utf-8")),
            {
                "prompt": "こんにちは",
                "identity": {
                    "providerType": "line",
                    "providerUserId": "U123",
                },
            },
        )
        self.assertEqual(self.line_replies[0]["messages"][0]["text"], "Agent response")
        self.assertEqual([item["event_kind"] for item in self.table.items], ["incoming", "outgoing"])
        self.assertEqual(self.table.items[1]["text"], "Agent response")

    def test_runtime_session_id_without_namespace_uses_line_user_id(self):
        os.environ["AGENTCORE_SESSION_NAMESPACE"] = ""
        session_id = self.handler.get_runtime_session_id(
            {
                "source": {
                    "type": "user",
                    "userId": "U123",
                }
            }
        )
        self.assertEqual(session_id, "U123")

    def test_agentcore_failure_falls_back_and_stores_outgoing(self):
        def fake_agentcore_client():
            class Client:
                def invoke_agent_runtime(_, **kwargs):
                    raise RuntimeError("boom")

            return Client()

        def fake_urlopen(req, timeout):
            self.line_replies.append(json.loads(req.data.decode("utf-8")))
            return FakeLineResponse()

        self.handler.agentcore_client = fake_agentcore_client

        with patch.object(self.handler.request, "urlopen", side_effect=fake_urlopen):
            response = self.handler.main(self.build_event(), SimpleNamespace(aws_request_id="ctx-1"))

        self.assertEqual(response["reply_status"], "success")
        self.assertEqual(self.line_replies[0]["messages"][0]["text"], "fallback")
        self.assertEqual(self.table.items[1]["text"], "fallback")

    def test_non_text_event_is_only_stored(self):
        event = {
            "requestId": "req-1",
            "destination": "dest-1",
            "events": [
                {
                    "type": "message",
                    "replyToken": "reply-1",
                    "timestamp": 1714471200000,
                    "webhookEventId": "event-1",
                    "source": {"type": "user", "userId": "U123"},
                    "message": {"type": "image"},
                }
            ],
        }

        response = self.handler.main(event, SimpleNamespace(aws_request_id="ctx-1"))

        self.assertFalse(response["reply_attempted"])
        self.assertEqual(len(self.table.items), 1)
        self.assertEqual(self.table.items[0]["event_kind"], "incoming")


if __name__ == "__main__":
    unittest.main()
