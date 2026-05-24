import base64
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / 'infra' / 'lambda_website_api' / 'handler.py'


class FakeLookupTable:
    def __init__(self, key_name):
        self.key_name = key_name
        self.items = {}

    def put_item(self, Item):
        self.items[Item[self.key_name]] = dict(Item)

    def get_item(self, Key):
        item = self.items.get(Key[self.key_name])
        if item is None:
            return {}
        return {'Item': dict(item)}

    def scan(self):
        return {'Items': [dict(item) for item in self.items.values()]}


class FakeSecretsManager:
    def __init__(self, values):
        self.values = values

    def get_secret_value(self, SecretId):
        return {'SecretString': self.values[SecretId]}


class FakeUrlResponse:
    def __init__(self, *, status=200, body=''):
        self.status = status
        self._body = body.encode('utf-8')

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return self._body


class WebsiteApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('website_api_handler', MODULE_PATH)
        module = importlib.util.module_from_spec(spec)

        fake_boto3 = ModuleType('boto3')
        fake_boto3.resource = lambda *args, **kwargs: None
        fake_boto3.client = lambda *args, **kwargs: None

        original_modules = {
            'boto3': sys.modules.get('boto3'),
        }
        sys.modules['boto3'] = fake_boto3
        try:
            spec.loader.exec_module(module)
        finally:
            for name, original in original_modules.items():
                if original is None:
                    del sys.modules[name]
                else:
                    sys.modules[name] = original
        cls.handler = module

    def setUp(self):
        os.environ['WEBSITE_UPDATE_REQUESTS_TABLE_NAME'] = 'website-update-requests'
        os.environ['USERS_TABLE_NAME'] = 'users'
        os.environ['USER_IDENTITY_LINKS_TABLE_NAME'] = 'user-identity-links'
        os.environ['WEBSITE_ADMIN_USER_ID'] = 'internal-user-1'
        os.environ['WEBSITE_GITHUB_REPO_OWNER'] = 'example-owner'
        os.environ['WEBSITE_GITHUB_REPO_NAME'] = 'namiki-site'
        os.environ['WEBSITE_GITHUB_REPO_BRANCH'] = 'main'
        os.environ['WEBSITE_GITHUB_CONTENT_PATH'] = 'site-content/site.json'
        os.environ['WEBSITE_GITHUB_DEPLOY_WORKFLOW'] = ''
        os.environ['WEBSITE_GITHUB_TOKEN_SECRET_NAME'] = 'website-content/github-token'
        os.environ['WEBSITE_GITHUB_API_BASE_URL'] = 'https://api.github.com'

        self.requests_table = FakeLookupTable('request_id')
        self.users_table = FakeLookupTable('user_id')
        self.identity_links_table = FakeLookupTable('provider_identity_key')
        self.handler.requests_table = lambda: self.requests_table
        self.handler.users_table = lambda: self.users_table
        self.handler.user_identity_links_table = lambda: self.identity_links_table
        self.handler.secretsmanager = FakeSecretsManager({'website-content/github-token': json.dumps({'token': 'ghp_test'})})
        self.handler._secret_cache.clear()

        self.users_table.put_item(
            Item={
                'user_id': 'internal-user-1',
                'display_name': 'Admin',
                'status': 'active',
                'created_at': '2026-05-01T00:00:00+00:00',
                'updated_at': '2026-05-01T00:00:00+00:00',
            }
        )
        self.users_table.put_item(
            Item={
                'user_id': 'internal-user-2',
                'display_name': 'Viewer',
                'status': 'active',
                'created_at': '2026-05-01T00:00:00+00:00',
                'updated_at': '2026-05-01T00:00:00+00:00',
            }
        )
        self.identity_links_table.put_item(
            Item={
                'provider_identity_key': 'LINE#U123',
                'provider': 'line',
                'provider_user_id': 'U123',
                'user_id': 'internal-user-1',
                'created_at': '2026-05-01T00:00:00+00:00',
            }
        )
        self.identity_links_table.put_item(
            Item={
                'provider_identity_key': 'LINE#U999',
                'provider': 'line',
                'provider_user_id': 'U999',
                'user_id': 'internal-user-2',
                'created_at': '2026-05-01T00:00:00+00:00',
            }
        )

        timestamps = iter([
            '2026-05-10T00:00:00+00:00',
            '2026-05-10T00:10:00+00:00',
            '2026-05-10T00:20:00+00:00',
        ])
        request_ids = iter(['req-1'])
        self.handler.utc_now_iso = lambda: next(timestamps)
        self.handler.uuid.uuid4 = lambda: next(request_ids)

    def auth_headers(self, provider_user_id='U123'):
        return {
            'X-Provider-Type': 'line',
            'X-Provider-User-Id': provider_user_id,
        }

    def invoke(self, event):
        return self.handler.main(event, SimpleNamespace(aws_request_id='ctx-1'))

    def parse_body(self, response):
        if not response['body']:
            return None
        return json.loads(response['body'])

    def test_create_request_requires_admin(self):
        response = self.invoke(
            {
                'resource': '/website-updates',
                'httpMethod': 'POST',
                'headers': self.auth_headers('U999'),
                'body': json.dumps({'changes': {'hero': {'headline': 'x', 'description': 'y'}}}),
            }
        )
        self.assertEqual(response['statusCode'], 403)

    def test_create_and_approve_request_publishes_to_github(self):
        create_response = self.invoke(
            {
                'resource': '/website-updates',
                'httpMethod': 'POST',
                'headers': self.auth_headers(),
                'body': json.dumps(
                    {
                        'changes': {
                            'hero': {
                                'headline': '新しい見出し',
                                'description': '新しい紹介文',
                            }
                        },
                        'note': 'hero update',
                    }
                ),
            }
        )
        self.assertEqual(create_response['statusCode'], 201)
        request_id = self.parse_body(create_response)['request']['requestId']

        current_content = self.handler.default_site_content()
        github_calls = []

        def fake_urlopen(req, timeout):
            github_calls.append(req)
            if req.method == 'GET':
                return FakeUrlResponse(
                    body=json.dumps(
                        {
                            'sha': 'sha-1',
                            'content': base64.b64encode(json.dumps(current_content, ensure_ascii=False).encode('utf-8')).decode('utf-8'),
                        }
                    )
                )
            body = json.loads(req.data.decode('utf-8'))
            decoded = json.loads(base64.b64decode(body['content']).decode('utf-8'))
            self.assertEqual(decoded['hero']['headline'], '新しい見出し')
            self.assertEqual(decoded['hero']['description'], '新しい紹介文')
            self.assertEqual(body['sha'], 'sha-1')
            self.assertEqual(body['branch'], 'main')
            return FakeUrlResponse(body=json.dumps({'commit': {'sha': 'commit-123'}}))

        with patch.object(self.handler.request, 'urlopen', side_effect=fake_urlopen):
            approve_response = self.invoke(
                {
                    'resource': '/website-updates/{requestId}/approve',
                    'httpMethod': 'POST',
                    'headers': self.auth_headers(),
                    'pathParameters': {'requestId': request_id},
                    'body': json.dumps({}),
                }
            )

        self.assertEqual(approve_response['statusCode'], 200)
        body = self.parse_body(approve_response)
        self.assertEqual(body['request']['status'], 'published')
        self.assertEqual(body['request']['githubCommitSha'], 'commit-123')
        self.assertEqual(len(github_calls), 2)
