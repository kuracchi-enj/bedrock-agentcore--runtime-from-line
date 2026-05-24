from __future__ import annotations

import base64
import json
import logging
import os
import sys
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from urllib import error, request

import boto3

_shared_python_dir = Path(__file__).resolve().parents[1] / 'lambda_shared' / 'python'
if _shared_python_dir.exists() and str(_shared_python_dir) not in sys.path:
    sys.path.append(str(_shared_python_dir))

from life_os_shared.common import error_response, parse_json_body, response
from life_os_shared.identity import resolve_internal_user_id_from_line_headers


logger = logging.getLogger()
logger.setLevel(logging.INFO)
dynamodb = boto3.resource('dynamodb')
secretsmanager = boto3.client('secretsmanager')

_secret_cache: dict[str, str] = {}

ALLOWED_TOP_LEVEL_KEYS = {
    'hero',
    'aboutSections',
    'nextGame',
    'scheduleItems',
    'gallery',
    'join',
    'contact',
}
FINAL_STATUSES = {'published', 'rejected', 'failed'}


class AdminPermissionError(PermissionError):
    pass


def requests_table():
    return dynamodb.Table(os.environ['WEBSITE_UPDATE_REQUESTS_TABLE_NAME'])


def users_table():
    return dynamodb.Table(os.environ['USERS_TABLE_NAME'])


def user_identity_links_table():
    return dynamodb.Table(os.environ['USER_IDENTITY_LINKS_TABLE_NAME'])


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def website_admin_user_id() -> str:
    return os.environ['WEBSITE_ADMIN_USER_ID'].strip()


def github_repo_owner() -> str:
    return os.environ['WEBSITE_GITHUB_REPO_OWNER'].strip()


def github_repo_name() -> str:
    return os.environ['WEBSITE_GITHUB_REPO_NAME'].strip()


def github_repo_branch() -> str:
    return os.environ.get('WEBSITE_GITHUB_REPO_BRANCH', 'main').strip() or 'main'


def github_content_path() -> str:
    return os.environ.get('WEBSITE_GITHUB_CONTENT_PATH', 'site-content/site.json').strip() or 'site-content/site.json'


def github_deploy_workflow() -> str:
    return os.environ.get('WEBSITE_GITHUB_DEPLOY_WORKFLOW', '').strip()


def github_token_secret_name() -> str:
    return os.environ['WEBSITE_GITHUB_TOKEN_SECRET_NAME'].strip()


def github_api_base_url() -> str:
    return os.environ.get('WEBSITE_GITHUB_API_BASE_URL', 'https://api.github.com').rstrip('/')


def require_non_empty_string(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{field_name} is required')
    return value.strip()


def normalize_optional_string(value: object, field_name: str) -> str:
    if value is None:
        return ''
    if not isinstance(value, str):
        raise ValueError(f'{field_name} must be a string')
    return value.strip()


def require_string_list(value: object, field_name: str, *, min_items: int = 0, max_items: int | None = None) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f'{field_name} must be a list')
    normalized: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f'{field_name}[{index}] must be a non-empty string')
        normalized.append(item.strip())
    if len(normalized) < min_items:
        raise ValueError(f'{field_name} must contain at least {min_items} items')
    if max_items is not None and len(normalized) > max_items:
        raise ValueError(f'{field_name} must contain at most {max_items} items')
    return normalized


def validate_instagram_url(value: object, field_name: str) -> str:
    url = require_non_empty_string(value, field_name)
    if not url.startswith('https://www.instagram.com/'):
        raise ValueError(f'{field_name} must be an Instagram URL')
    return url


def default_site_content() -> dict:
    return {
        'hero': {
            'headline': '経験者も未経験者も楽しく本気で。',
            'description': '並木ソフトは神奈川県横浜市泉区を拠点に活動するソフトボールチームです。「楽しく」かつ「本気でやる」をモットーに日曜日メインで活動をしています。',
        },
        'aboutSections': [
            {
                'id': '01',
                'title': '楽しくやる',
                'body': '本気でプレーするにもまずは楽しいと思えることが大事。楽しく元気に活動中！',
            },
            {
                'id': '02',
                'title': '本気でプレーして勝ちに行く',
                'body': 'やるからには本気でプレーして試合に勝ちに行く。',
            },
            {
                'id': '03',
                'title': '参加しやすい環境へ',
                'body': '野球・ソフトボール未経験者でも出場機会を得やすい環境。チーム全員が参加して「楽しかった！またいこう！」と思えるような環境を目指しています。',
            },
        ],
        'nextGame': {
            'dateLabel': '2026.5.10 SUN',
            'opponent': '中村サンダース',
            'location': '和泉遊水池グラウンド',
            'time': '10:00~',
        },
        'scheduleItems': [],
        'gallery': {
            'instagramPostUrls': [
                'https://www.instagram.com/p/DXTZ1QzE4yA/',
                'https://www.instagram.com/p/DXobsYuE7DG/',
                'https://www.instagram.com/reel/DXob1OYkx36/',
            ]
        },
        'join': {
            'headline': 'まずは見学からでも！チームメンバーと交流しませんか？',
            'body': '選手として参加したい方、まずは雰囲気を見たい方、どちらも大歓迎です！また、練習試合や合同練習のお誘いもお待ちしています！InstagramのDMからお気軽にご連絡ください。チームメンバーと交流してみませんか？',
        },
        'contact': {
            'instagramUrl': 'https://www.instagram.com/namiki_softball/',
        },
    }


def validate_hero(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError('hero must be an object')
    return {
        'headline': require_non_empty_string(value.get('headline'), 'hero.headline'),
        'description': require_non_empty_string(value.get('description'), 'hero.description'),
    }


def validate_about_sections(value: object) -> list[dict]:
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError('aboutSections must be a list with exactly 3 items')
    sections: list[dict] = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise ValueError(f'aboutSections[{index - 1}] must be an object')
        sections.append(
            {
                'id': f'{index:02d}',
                'title': require_non_empty_string(item.get('title'), f'aboutSections[{index - 1}].title'),
                'body': require_non_empty_string(item.get('body'), f'aboutSections[{index - 1}].body'),
            }
        )
    return sections


def validate_next_game(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError('nextGame must be an object')
    return {
        'dateLabel': require_non_empty_string(value.get('dateLabel'), 'nextGame.dateLabel'),
        'opponent': require_non_empty_string(value.get('opponent'), 'nextGame.opponent'),
        'location': require_non_empty_string(value.get('location'), 'nextGame.location'),
        'time': require_non_empty_string(value.get('time'), 'nextGame.time'),
    }


def validate_schedule_items(value: object) -> list[dict]:
    if not isinstance(value, list):
        raise ValueError('scheduleItems must be a list')
    items: list[dict] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(f'scheduleItems[{index}] must be an object')
        items.append(
            {
                'date': require_non_empty_string(item.get('date'), f'scheduleItems[{index}].date'),
                'title': require_non_empty_string(item.get('title'), f'scheduleItems[{index}].title'),
                'details': require_string_list(item.get('details') or [], f'scheduleItems[{index}].details', max_items=8),
            }
        )
    return items


def validate_gallery(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError('gallery must be an object')
    raw_urls = value.get('instagramPostUrls')
    if not isinstance(raw_urls, list) or not 1 <= len(raw_urls) <= 3:
        raise ValueError('gallery.instagramPostUrls must contain between 1 and 3 items')
    urls = [validate_instagram_url(item, f'gallery.instagramPostUrls[{index}]') for index, item in enumerate(raw_urls)]
    return {'instagramPostUrls': urls}


def validate_join(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError('join must be an object')
    return {
        'headline': require_non_empty_string(value.get('headline'), 'join.headline'),
        'body': require_non_empty_string(value.get('body'), 'join.body'),
    }


def validate_contact(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError('contact must be an object')
    return {'instagramUrl': validate_instagram_url(value.get('instagramUrl'), 'contact.instagramUrl')}


def validate_changes(value: object) -> dict:
    if not isinstance(value, dict) or not value:
        raise ValueError('changes must be a non-empty object')
    unknown_keys = sorted(set(value.keys()) - ALLOWED_TOP_LEVEL_KEYS)
    if unknown_keys:
        raise ValueError(f'unsupported website update fields: {", ".join(unknown_keys)}')
    normalized: dict = {}
    if 'hero' in value:
        normalized['hero'] = validate_hero(value['hero'])
    if 'aboutSections' in value:
        normalized['aboutSections'] = validate_about_sections(value['aboutSections'])
    if 'nextGame' in value:
        normalized['nextGame'] = validate_next_game(value['nextGame'])
    if 'scheduleItems' in value:
        normalized['scheduleItems'] = validate_schedule_items(value['scheduleItems'])
    if 'gallery' in value:
        normalized['gallery'] = validate_gallery(value['gallery'])
    if 'join' in value:
        normalized['join'] = validate_join(value['join'])
    if 'contact' in value:
        normalized['contact'] = validate_contact(value['contact'])
    return normalized


def normalize_site_content(content: object) -> dict:
    if not isinstance(content, dict):
        content = {}
    merged = deepcopy(default_site_content())
    for key in ALLOWED_TOP_LEVEL_KEYS:
        if key in content:
            merged[key] = content[key]
    return apply_changes(merged, merged)


def apply_changes(base_content: dict, changes: dict) -> dict:
    merged = deepcopy(base_content)
    validated_changes = validate_changes(changes)
    for key, value in validated_changes.items():
        merged[key] = value
    return merged


def summarize_changes(changes: dict) -> str:
    labels = {
        'hero': 'ヒーロー',
        'aboutSections': 'チーム紹介',
        'nextGame': '次戦情報',
        'scheduleItems': '試合日程',
        'gallery': 'Instagram投稿',
        'join': '参加案内',
        'contact': '連絡先',
    }
    return ' / '.join(labels[key] for key in changes.keys())


def serialize_request(item: dict) -> dict:
    return {
        'requestId': item['request_id'],
        'status': item['status'],
        'requestedByUserId': item['requested_by_user_id'],
        'approvedByUserId': item.get('approved_by_user_id', ''),
        'note': item.get('note', ''),
        'changeSummary': item.get('change_summary', ''),
        'requestedChanges': item.get('requested_changes', {}),
        'rejectionReason': item.get('rejection_reason', ''),
        'createdAt': item.get('created_at', ''),
        'approvedAt': item.get('approved_at', ''),
        'publishedAt': item.get('published_at', ''),
        'githubCommitSha': item.get('github_commit_sha', ''),
        'workflowDispatch': bool(item.get('workflow_dispatch', False)),
        'publishMessage': item.get('publish_message', ''),
    }


def get_request_or_404(request_id: str) -> dict | None:
    item = requests_table().get_item(Key={'request_id': request_id}).get('Item')
    if item is None:
        return None
    return item


def require_admin_user(event: dict) -> str:
    user_id = resolve_internal_user_id_from_line_headers(
        event,
        users_table=users_table(),
        user_identity_links_table=user_identity_links_table(),
    )
    if user_id != website_admin_user_id():
        raise AdminPermissionError('website updates are only allowed for the administrator')
    return user_id


def get_secret_string(secret_name: str) -> str:
    cached = _secret_cache.get(secret_name)
    if cached is not None:
        return cached
    value = secretsmanager.get_secret_value(SecretId=secret_name).get('SecretString', '')
    _secret_cache[secret_name] = value
    return value


def extract_github_token(secret_payload: str) -> str:
    raw = secret_payload.strip()
    if not raw:
        raise ValueError('GitHub token secret is empty')
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    if isinstance(parsed, str) and parsed.strip():
        return parsed.strip()
    if isinstance(parsed, dict):
        for key in ('token', 'githubToken', 'accessToken', 'pat'):
            value = parsed.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    raise ValueError('GitHub token secret must contain a token')


def require_repo_configuration() -> None:
    if not github_repo_owner() or not github_repo_name() or github_repo_owner() == 'changeme-owner':
        raise ValueError('website repo configuration is incomplete')


def github_api_request(*, method: str, path: str, body: dict | None = None) -> dict:
    require_repo_configuration()
    token = extract_github_token(get_secret_string(github_token_secret_name()))
    url = f"{github_api_base_url()}{path}"
    payload = None
    headers = {
        'Accept': 'application/vnd.github+json',
        'Authorization': f'Bearer {token}',
        'User-Agent': 'life-os-website-updater',
        'X-GitHub-Api-Version': '2022-11-28',
    }
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = request.Request(url, data=payload, headers=headers, method=method)
    try:
        with request.urlopen(req, timeout=20) as response:
            raw = response.read().decode('utf-8')
            return json.loads(raw) if raw else {}
    except error.HTTPError as exc:
        raw = exc.read().decode('utf-8', errors='replace')
        if exc.code == 404:
            raise FileNotFoundError(path) from exc
        try:
            detail = json.loads(raw)
        except json.JSONDecodeError:
            detail = {'message': raw or f'github api returned status {exc.code}'}
        raise RuntimeError(f'github api request failed: {detail}') from exc


def fetch_site_content_from_github() -> tuple[dict, str | None]:
    path = f"/repos/{github_repo_owner()}/{github_repo_name()}/contents/{github_content_path()}?ref={github_repo_branch()}"
    try:
        payload = github_api_request(method='GET', path=path)
    except FileNotFoundError:
        return normalize_site_content(default_site_content()), None
    content = payload.get('content', '')
    sha = payload.get('sha')
    if not isinstance(content, str):
        raise RuntimeError('github contents response did not include file content')
    decoded = base64.b64decode(content.encode('utf-8')).decode('utf-8')
    parsed = json.loads(decoded)
    return normalize_site_content(parsed), sha


def update_site_content_in_github(*, content: dict, sha: str | None, request_id: str) -> str:
    serialized = json.dumps(content, ensure_ascii=False, indent=2) + '\n'
    body = {
        'message': f'Update Namiki website content ({request_id})',
        'content': base64.b64encode(serialized.encode('utf-8')).decode('utf-8'),
        'branch': github_repo_branch(),
    }
    if sha:
        body['sha'] = sha
    path = f"/repos/{github_repo_owner()}/{github_repo_name()}/contents/{github_content_path()}"
    payload = github_api_request(method='PUT', path=path, body=body)
    commit = payload.get('commit') or {}
    commit_sha = commit.get('sha')
    if not isinstance(commit_sha, str) or not commit_sha.strip():
        raise RuntimeError('github contents update did not return a commit sha')
    return commit_sha.strip()


def dispatch_deploy_workflow() -> bool:
    workflow = github_deploy_workflow()
    if not workflow:
        return False
    path = f"/repos/{github_repo_owner()}/{github_repo_name()}/actions/workflows/{workflow}/dispatches"
    github_api_request(
        method='POST',
        path=path,
        body={'ref': github_repo_branch()},
    )
    return True


def create_website_update(event: dict) -> dict:
    user_id = require_admin_user(event)
    payload = parse_json_body(event)
    changes = validate_changes(payload.get('changes'))
    note = normalize_optional_string(payload.get('note'), 'note')
    now = utc_now_iso()
    request_id = str(uuid.uuid4())
    item = {
        'request_id': request_id,
        'requested_by_user_id': user_id,
        'status': 'pending_approval',
        'requested_changes': changes,
        'change_summary': summarize_changes(changes),
        'note': note,
        'created_at': now,
        'updated_at': now,
        'approved_by_user_id': '',
        'approved_at': '',
        'published_at': '',
        'github_commit_sha': '',
        'workflow_dispatch': False,
        'publish_message': '',
        'rejection_reason': '',
    }
    requests_table().put_item(Item=item)
    return response(201, {'request': serialize_request(item)})


def list_website_updates(event: dict) -> dict:
    require_admin_user(event)
    items = requests_table().scan().get('Items', [])
    items.sort(key=lambda item: (item.get('created_at', ''), item.get('request_id', '')), reverse=True)
    return response(200, {'requests': [serialize_request(item) for item in items]})


def get_website_update(event: dict, request_id: str) -> dict:
    require_admin_user(event)
    item = get_request_or_404(request_id)
    if item is None:
        return error_response(404, 'website update request not found')
    return response(200, {'request': serialize_request(item)})


def approve_website_update(event: dict, request_id: str) -> dict:
    user_id = require_admin_user(event)
    item = get_request_or_404(request_id)
    if item is None:
        return error_response(404, 'website update request not found')
    if item['status'] in FINAL_STATUSES:
        raise ValueError(f"request status {item['status']} cannot be approved")

    current_content, current_sha = fetch_site_content_from_github()
    merged_content = apply_changes(current_content, item['requested_changes'])
    current_serialized = json.dumps(current_content, ensure_ascii=False, sort_keys=True)
    merged_serialized = json.dumps(merged_content, ensure_ascii=False, sort_keys=True)
    approved_at = utc_now_iso()

    if current_serialized == merged_serialized:
        updated = {
            **item,
            'status': 'published',
            'approved_by_user_id': user_id,
            'approved_at': approved_at,
            'published_at': approved_at,
            'updated_at': approved_at,
            'publish_message': 'No content changes were necessary.',
        }
        requests_table().put_item(Item=updated)
        return response(200, {'request': serialize_request(updated)})

    commit_sha = update_site_content_in_github(content=merged_content, sha=current_sha, request_id=request_id)
    workflow_dispatch = dispatch_deploy_workflow()
    updated = {
        **item,
        'status': 'published',
        'approved_by_user_id': user_id,
        'approved_at': approved_at,
        'published_at': approved_at,
        'updated_at': approved_at,
        'github_commit_sha': commit_sha,
        'workflow_dispatch': workflow_dispatch,
        'publish_message': 'Published to the configured website repository.',
    }
    requests_table().put_item(Item=updated)
    return response(200, {'request': serialize_request(updated)})


def reject_website_update(event: dict, request_id: str) -> dict:
    user_id = require_admin_user(event)
    item = get_request_or_404(request_id)
    if item is None:
        return error_response(404, 'website update request not found')
    if item['status'] in FINAL_STATUSES:
        raise ValueError(f"request status {item['status']} cannot be rejected")
    payload = parse_json_body(event)
    reason = normalize_optional_string(payload.get('reason'), 'reason')
    now = utc_now_iso()
    updated = {
        **item,
        'status': 'rejected',
        'approved_by_user_id': user_id,
        'approved_at': now,
        'updated_at': now,
        'rejection_reason': reason,
        'publish_message': 'Rejected by administrator.',
    }
    requests_table().put_item(Item=updated)
    return response(200, {'request': serialize_request(updated)})


def route(event: dict) -> dict:
    http_method = event.get('httpMethod', '')
    resource = event.get('resource', '')
    path_parameters = event.get('pathParameters') or {}
    request_id = path_parameters.get('requestId')

    if resource == '/website-updates' and http_method == 'POST':
        return create_website_update(event)
    if resource == '/website-updates' and http_method == 'GET':
        return list_website_updates(event)
    if resource == '/website-updates/{requestId}' and http_method == 'GET' and request_id:
        return get_website_update(event, request_id)
    if resource == '/website-updates/{requestId}/approve' and http_method == 'POST' and request_id:
        return approve_website_update(event, request_id)
    if resource == '/website-updates/{requestId}/reject' and http_method == 'POST' and request_id:
        return reject_website_update(event, request_id)
    return error_response(404, 'route not found')


def main(event, context):
    try:
        return route(event)
    except AdminPermissionError as exc:
        logger.info('Website API forbidden: %s', exc)
        return error_response(403, str(exc))
    except PermissionError as exc:
        logger.info('Website API permission error: %s', exc)
        return error_response(401, str(exc))
    except ValueError as exc:
        logger.info('Website API validation error: %s', exc)
        return error_response(400, str(exc))
    except Exception:
        logger.exception('Website API request failed')
        return error_response(500, 'internal server error')
