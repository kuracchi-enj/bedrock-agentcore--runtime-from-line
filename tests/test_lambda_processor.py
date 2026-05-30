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

    def get_item(self, Key):
        for item in reversed(self.items):
            if item.get("pk") == Key.get("pk") and item.get("sk") == Key.get("sk"):
                return {"Item": item}
        return {}


class FakeResponseBody:
    def __init__(self, payload: str):
        self.payload = payload

    def read(self):
        return self.payload.encode("utf-8")


class FakeLineResponse:
    def __init__(self, *, status=200, body=b"", headers=None):
        self.status = status
        self._body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return self._body


class FakeS3:
    def __init__(self):
        self.puts = []

    def put_object(self, **kwargs):
        self.puts.append(kwargs)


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
        os.environ["LINE_CONTENT_BUCKET_NAME"] = "line-content-bucket"
        os.environ["AGENTCORE_RUNTIME_ARN"] = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/test"
        os.environ["AGENTCORE_AWS_REGION"] = "us-east-1"
        os.environ["AGENTCORE_FALLBACK_REPLY_TEXT"] = "fallback"
        os.environ["AGENTCORE_IMAGE_PROMPT"] = "analyze image"
        os.environ["AGENTCORE_SESSION_NAMESPACE"] = "v5"

        self.table = FakeTable()
        self.fake_s3 = FakeS3()
        self.line_replies = []
        self.agentcore_payloads = []

        self.handler._secret_cache.clear()
        self.handler.agentcore = None
        self.handler.s3 = self.fake_s3
        self.handler.table = lambda: self.table
        self.handler.get_secret = lambda _: "token"

    def build_text_event(self, text="こんにちは", user_id="U123"):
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

    def build_image_event(self, provider_type="line"):
        return {
            "requestId": "req-1",
            "destination": "dest-1",
            "events": [
                {
                    "type": "message",
                    "replyToken": "reply-1",
                    "timestamp": 1714471200000,
                    "webhookEventId": "event-1",
                    "source": {"type": "user", "userId": "U123"},
                    "message": {
                        "id": "msg-1",
                        "type": "image",
                        "contentProvider": {"type": provider_type},
                    },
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
            response = self.handler.main(self.build_text_event(), SimpleNamespace(aws_request_id="ctx-1"))

        self.assertEqual(response["reply_status"], "success")
        self.assertEqual(len(self.agentcore_payloads), 1)
        self.assertEqual(self.agentcore_payloads[0]["runtimeSessionId"], "U123:v5")
        self.assertEqual(
            json.loads(self.agentcore_payloads[0]["payload"].decode("utf-8")),
            {
                "prompt": "こんにちは",
                "runtimeSessionId": "U123:v5",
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

    def test_clear_command_rotates_session_and_skips_agentcore(self):
        def fake_urlopen(req, timeout):
            self.line_replies.append(json.loads(req.data.decode("utf-8")))
            return FakeLineResponse()

        with patch.object(self.handler.request, "urlopen", side_effect=fake_urlopen):
            response = self.handler.main(self.build_text_event(text="クリア"), SimpleNamespace(aws_request_id="ctx-1"))

        self.assertEqual(response["reply_status"], "success")
        self.assertEqual(self.line_replies[0]["messages"][0]["text"], self.handler.SESSION_CLEAR_REPLY_TEXT)
        self.assertEqual(len(self.agentcore_payloads), 0)
        session_meta = self.table.get_item(Key={"pk": "USER#U123", "sk": self.handler.SESSION_META_SORT_KEY})["Item"]
        self.assertEqual(session_meta["session_version"], "1714471200000")
        session_id = self.handler.get_runtime_session_id({"source": {"type": "user", "userId": "U123"}})
        self.assertEqual(session_id, "U123:v5:1714471200000")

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
            response = self.handler.main(self.build_text_event(), SimpleNamespace(aws_request_id="ctx-1"))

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
                    "message": {"type": "video"},
                }
            ],
        }

        response = self.handler.main(event, SimpleNamespace(aws_request_id="ctx-1"))

        self.assertFalse(response["reply_attempted"])
        self.assertEqual(len(self.table.items), 1)
        self.assertEqual(self.table.items[0]["event_kind"], "incoming")

    def test_image_message_fetches_content_uploads_s3_and_invokes_agentcore(self):
        def fake_agentcore_client():
            class Client:
                def invoke_agent_runtime(_, **kwargs):
                    self.agentcore_payloads.append(kwargs)
                    return {
                        "statusCode": 200,
                        "response": FakeResponseBody(json.dumps({"message": "image analyzed"})),
                    }

            return Client()

        def fake_urlopen(req, timeout):
            if req.full_url.endswith("/content"):
                self.assertEqual(req.full_url, "https://api-data.line.me/v2/bot/message/msg-1/content")
                self.assertEqual(req.headers["Authorization"], "Bearer token")
                return FakeLineResponse(
                    body=b"\x89PNG\r\n\x1a\n",
                    headers={"Content-Type": "image/png"},
                )
            self.line_replies.append(json.loads(req.data.decode("utf-8")))
            return FakeLineResponse()

        self.handler.agentcore_client = fake_agentcore_client

        with patch.object(self.handler.request, "urlopen", side_effect=fake_urlopen):
            response = self.handler.main(self.build_image_event(), SimpleNamespace(aws_request_id="ctx-1"))

        self.assertEqual(response["reply_status"], "success")
        self.assertEqual(len(self.fake_s3.puts), 1)
        s3_put = self.fake_s3.puts[0]
        self.assertEqual(s3_put["Bucket"], "line-content-bucket")
        self.assertTrue(s3_put["Key"].endswith("event-1-msg-1.png"))
        self.assertEqual(s3_put["ContentType"], "image/png")
        payload = json.loads(self.agentcore_payloads[0]["payload"].decode("utf-8"))
        self.assertEqual(payload["prompt"], "analyze image")
        self.assertEqual(payload["runtimeSessionId"], "U123:v5")
        self.assertEqual(
            payload["attachments"],
            [
                {
                    "type": "image",
                    "s3Bucket": "line-content-bucket",
                    "s3Key": s3_put["Key"],
                    "mediaType": "image/png",
                    "lineMessageId": "msg-1",
                }
            ],
        )
        self.assertEqual(self.line_replies[0]["messages"][0]["text"], "image analyzed")
        self.assertEqual(self.table.items[0]["message_type"], "image")
        self.assertEqual(self.table.items[0]["line_message_id"], "msg-1")
        self.assertEqual(self.table.items[0]["content_type"], "image/png")
        self.assertEqual(self.table.items[0]["s3_bucket"], "line-content-bucket")
        self.assertEqual(self.table.items[0]["s3_key"], s3_put["Key"])

    def test_image_message_with_external_provider_falls_back(self):
        def fake_urlopen(req, timeout):
            self.line_replies.append(json.loads(req.data.decode("utf-8")))
            return FakeLineResponse()

        with patch.object(self.handler.request, "urlopen", side_effect=fake_urlopen):
            response = self.handler.main(
                self.build_image_event(provider_type="external"),
                SimpleNamespace(aws_request_id="ctx-1"),
            )

        self.assertEqual(response["reply_status"], "success")
        self.assertEqual(len(self.fake_s3.puts), 0)
        self.assertEqual(len(self.agentcore_payloads), 0)
        self.assertEqual(self.line_replies[0]["messages"][0]["text"], "fallback")


if __name__ == "__main__":
    unittest.main()
