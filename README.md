# bedrock-agentcore--runtime-from-line

LINE Messaging API で受けたテキストメッセージや画像メッセージを、Amazon Bedrock AgentCore Runtime 上で動かした Strands Agent に渡して応答し、返信結果と受信イベントを DynamoDB に保存するサンプルです。

このリポジトリでは次の流れを最小構成で実装しています。

1. LINE Official Account を作成する
2. Messaging API を有効化する
3. JWT を使って channel access token v2.1 を発行する
4. CDK で API Gateway / Lambda / DynamoDB / AgentCore Runtime をデプロイする
5. LINE Webhook から AgentCore Runtime を同期呼び出しして返信する

このバージョンでは、LINE 会話ログの監査保存に加えて、Strands Agents の AgentSkills から呼び出せるタスク管理 API、家計簿 API、Google Calendar 連携のスケジュール API、さらに Cognito 認証付きダッシュボードも CDK で構築します。

## 全体像

```text
LINE User
  -> LINE Platform
  -> API Gateway POST /line/webhook
  -> Lambda1: line-webhook-receiver
     - x-line-signature を検証
     - payload を Lambda2 に同期委譲
  -> Lambda2: line-webhook-processor
     - incoming event を DynamoDB に保存
     - text と image message を AgentCore Runtime に同期連携
     - image は LINE content API から取得して S3 に保存
     - LINE userId を AgentCore Runtime payload に渡す
     - 応答文を LINE Reply API へ返す
     - outgoing event を DynamoDB に保存
  -> Bedrock AgentCore Runtime
     - DockerImageAsset で publish されたコンテナを実行
     - Strands Agent + AgentSkills + task/finance/schedule tools で応答生成
     - image は S3 から読み出して multimodal input としてモデルへ渡す
     - Task API / Finance API を caller identity 付きで呼び出す
     - Schedule API 経由で Google Calendar を参照・更新する
  -> API Gateway
     - /tasks
     - /finance-entries
     - /schedule-events
  -> DashboardStack
     - S3 + CloudFront で静的ダッシュボードを配信
     - Cognito User Pool でログイン
     - API Gateway /dashboard/* を Cognito 保護付きで公開
     - dashboard-read-api-handler で task / finance / schedule を read-only 取得
  -> Lambda
     - task-api-handler
     - finance-api-handler
     - schedule-api-handler
     - dashboard-read-api-handler
  -> DynamoDB
     - tasks
     - finance-entries
     - users
     - user-identity-links
  -> Amazon Bedrock
     - Claude Sonnet inference profile を呼び出し
```

## アーキテクチャ

構成要素は次の通りです。

- API Gateway: LINE からの Webhook 受信口
- Lambda1 `line-webhook-receiver`: LINE 署名検証と Lambda2 への委譲
- Lambda2 `line-webhook-processor`: DynamoDB 保存、AgentCore 呼び出し、LINE reply 実行
- DynamoDB `line-conversation-events`: incoming / outgoing イベント監査ログ
- S3 `line-content`: LINE 画像保存用バケット
- API Gateway `task-management-api`: タスク CRUD / 一覧取得 API
- API Gateway `life-os-dashboard-api`: Cognito 保護付き read-only dashboard API
- Lambda `task-api-handler`: タスク API の単一ハンドラー
- DynamoDB `tasks`: タスク保存用テーブル
- Lambda `finance-api-handler`: 家計簿 API の単一ハンドラー
- Lambda `schedule-api-handler`: Google Calendar facade API の単一ハンドラー
- Lambda `dashboard-read-api-handler`: Dashboard 向け read-only API
- DynamoDB `finance-entries`: 家計簿データ保存用テーブル
- DynamoDB `users`: internal user 管理テーブル
- DynamoDB `user-identity-links`: LINE userId と internal user の対応表
- S3 `dashboard`: 静的ダッシュボード配信用バケット
- CloudFront `dashboard`: ダッシュボード配信
- Cognito User Pool: ダッシュボード認証
- Bedrock AgentCore Runtime: Strands Agent の実行基盤
- DockerImageAsset: AgentCore Runtime 用コンテナイメージの build / publish
- Secrets Manager:
  - `line-webhook-receiver/channel-secret`
  - `line-webhook-receiver/channel-access-token`
  - `google-calendar/client-secret`
  - `google-calendar/refresh-token`

この構成を選んだ理由は次の通りです。

- LINE の Webhook 署名検証を Agent 推論と分けて責務を明確にするため
- LINE の返信と受信ログ保存を Lambda2 に集約し、Agent 差し替えをしやすくするため
- Agent 本体を Docker 化して、ローカル検証と AgentCore Runtime デプロイ先を揃えるため
- channel access token を Secrets Manager へ寄せて、Git リポジトリに秘密を置かないため

## リポジトリ構成

```text
.
├── README.md
├── cdk.json
├── requirements.txt
├── .env.example
├── frontend/
│   ├── index.html
│   ├── app.js
│   └── styles.css
├── generate_line_signing_key.py
├── generate_jwt.py
├── strands_agent/
│   ├── Dockerfile
│   ├── README.md
│   ├── requirements.txt
│   ├── agent.py
│   ├── finance_tools.py
│   ├── local_chat.py
│   ├── runtime_app.py
│   ├── schedule_tools.py
│   ├── task_tools.py
│   └── skills/
│       ├── money-management/
│       │   └── SKILL.md
│       ├── schedule-management/
│       │   └── SKILL.md
│       └── task-management/
│           └── SKILL.md
├── infra/
│   ├── app.py
│   ├── requirements.txt
│   ├── lambda_ingress/
│   │   ├── handler.py
│   │   └── requirements.txt
│   ├── lambda_processor/
│   │   ├── handler.py
│   │   └── requirements.txt
│   ├── lambda_task_api/
│   │   ├── handler.py
│   ├── lambda_task_user_bootstrap/
│   │   └── handler.py
│   ├── lambda_finance_api/
│   │   └── handler.py
│   ├── lambda_schedule_api/
│   │   └── handler.py
│   ├── lambda_dashboard_api/
│   │   └── handler.py
│   ├── lambda_shared/
│   │   └── python/
│   │       └── life_os_shared/
│   │           ├── common.py
│   │           ├── finance.py
│   │           ├── identity.py
│   │           ├── schedule.py
│   │           └── tasks.py
│   └── src/
│       ├── dashboard_stack.py
│       ├── line_webhook_receiver_stack.py
│       └── task_management_stack.py
└── tests/
    ├── test_dashboard_api.py
    ├── test_lambda_processor.py
    ├── test_runtime_app.py
    ├── test_schedule_api.py
    ├── test_task_api.py
    └── test_finance_api.py
```

各ファイルの役割は次の通りです。

- `generate_line_signing_key.py`: LINE assertion signing key 用の RSA JWK 生成
- `generate_jwt.py`: channel access token v2.1 発行用 JWT 生成
- `strands_agent/agent.py`: Strands Agent 定義
- `strands_agent/task_tools.py`: タスク API 呼び出し tool
- `strands_agent/finance_tools.py`: 家計簿 API 呼び出し tool
- `strands_agent/schedule_tools.py`: スケジュール API 呼び出し tool
- `strands_agent/time_tools.py`: 現在日時取得 tool
- `strands_agent/local_chat.py`: stdin -> agent -> stdout のローカル検証
- `strands_agent/runtime_app.py`: AgentCore Runtime の entrypoint。S3 上の画像を multimodal input に変換して実行
- `frontend/app.js`: Cognito Hosted UI + PKCE でログインし、ダッシュボード API を読む SPA
- `infra/src/line_webhook_receiver_stack.py`: LINE webhook / AgentCore Runtime 側の CDK スタック
- `infra/src/task_management_stack.py`: タスク管理 API の CDK スタック
- `infra/src/dashboard_stack.py`: ダッシュボード配信 / Cognito / dashboard API の CDK スタック
- `infra/lambda_ingress/handler.py`: LINE 署名検証
- `infra/lambda_processor/handler.py`: AgentCore 呼び出しと返信処理
- `infra/lambda_task_api/handler.py`: タスク管理 API Lambda
- `infra/lambda_finance_api/handler.py`: 家計簿 API Lambda
- `infra/lambda_schedule_api/handler.py`: Google Calendar facade API Lambda
- `infra/lambda_dashboard_api/handler.py`: Cognito 保護付き dashboard read API Lambda
- `infra/lambda_shared/python/life_os_shared/`: Lambda 間で共有する read / identity helper
- `infra/lambda_task_user_bootstrap/handler.py`: 初期ユーザ投入用 Custom Resource Lambda

## タスク管理 API

初期版では、AgentSkills から呼びやすい最小構成として、公開 REST API の CRUD + 一覧を提供します。

- `POST /tasks`
- `GET /tasks`
- `GET /tasks/{taskId}`
- `PUT /tasks/{taskId}`
- `DELETE /tasks/{taskId}`

タスク項目は次の通りです。

- `taskId`
- `title`
- `description`
- `status`: `todo` / `in_progress` / `done`
- `dueDate`
- `createdAt`
- `updatedAt`

`POST /tasks` の例:

```json
{
  "title": "牛乳を買う",
  "description": "帰宅前にスーパーへ寄る",
  "status": "todo",
  "dueDate": "2026-05-02T09:00:00+09:00"
}
```

Task API は body や query で `userId` を受け取りません。caller identity をヘッダで受け、`user-identity-links` から internal user を解決します。

- `X-Provider-Type: line`
- `X-Provider-User-Id: <LINE userId>`

`GET /tasks` のレスポンス例:

```json
{
  "tasks": [
    {
      "taskId": "7d9d21f7-2d5a-4fa7-8e2e-2ab9bfe9f55c",
      "title": "牛乳を買う",
      "description": "帰宅前にスーパーへ寄る",
      "status": "todo",
      "dueDate": "2026-05-02T09:00:00+09:00",
      "createdAt": "2026-05-01T10:00:00+00:00",
      "updatedAt": "2026-05-01T10:00:00+00:00"
    }
  ]
}
```

## 家計簿 API

家計簿データも同じ identity 解決方式で扱います。初期版の API は次の通りです。

- `POST /finance-entries`
- `GET /finance-entries`
- `GET /finance-entries/{entryId}`
- `PUT /finance-entries/{entryId}`
- `DELETE /finance-entries/{entryId}`

主要項目は次の通りです。

- `entryId`
- `entryType`: `income` / `expense`
- `amount`: 正の整数
- `currency`: 初期版は既定で `JPY`
- `counterparty`
- `category`
- `note`
- `transactionAt`
- `createdAt`
- `updatedAt`

`POST /finance-entries` の例:

```json
{
  "entryType": "expense",
  "amount": 1200,
  "currency": "JPY",
  "counterparty": "セブンイレブン",
  "category": "食費",
  "note": "昼食",
  "transactionAt": "2026-05-01T12:30:00+09:00"
}
```

## スケジュール API

Google Calendar を主データ源として扱う facade API です。初期版の API は次の通りです。

- `POST /schedule-events`
- `GET /schedule-events`
- `GET /schedule-events/{eventId}`
- `PUT /schedule-events/{eventId}`
- `DELETE /schedule-events/{eventId}`

主要項目は次の通りです。

- `eventId`
- `title`
- `description`
- `startAt`
- `endAt`
- `allDay`
- `location`
- `scheduleType`: `general` / `billing` / `salary`
- `managedByLifeOs`
- `createdAt`
- `updatedAt`

`POST /schedule-events` の例:

```json
{
  "title": "カード支払日",
  "startAt": "2026-05-27",
  "allDay": true,
  "scheduleType": "billing",
  "description": "メインカードの引き落とし日"
}
```

`GET /schedule-events` は次の query を受け付けます。

- `from`
- `to`
- `scheduleType`
- `q`

一覧取得は Google Calendar 上の既存予定も含めて返します。`managedByLifeOs=true` のものが Life OS から作成した予定です。

`GET /finance-entries` は次の query を受け付けます。

- `entryType`
- `category`
- `from`
- `to`

レスポンス例:

```json
{
  "financeEntries": [
    {
      "entryId": "2e6935fc-5d9b-48e6-bcf8-0ce3f6d9ccaa",
      "entryType": "expense",
      "amount": 1200,
      "currency": "JPY",
      "counterparty": "セブンイレブン",
      "category": "食費",
      "note": "昼食",
      "transactionAt": "2026-05-01T12:30:00+09:00",
      "createdAt": "2026-05-01T03:30:00+00:00",
      "updatedAt": "2026-05-01T03:30:00+00:00"
    }
  ]
}
```

## 初期ユーザ投入

`TaskManagementStack` では deploy 時に初期ユーザと LINE 連携情報を投入します。再デプロイ時も同じ値で upsert されます。

```bash
cdk deploy TaskManagementStack \
  --parameters InitialUserId=life-os-user-001 \
  --parameters InitialUserDisplayName=kuracchi \
  --parameters InitialLineUserId=Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx \
  --parameters GoogleCalendarClientId=149215056848-nt9j55glaeir1852p48em6pka628dhd5.apps.googleusercontent.com
```

Google Calendar 連携を使う場合は、事前に Secrets Manager に次を用意します。

- `google-calendar/client-secret`
- `google-calendar/refresh-token`

## ダッシュボード API

ダッシュボードは専用の read-only API を使います。既存の LINE / AgentSkills 用 API をブラウザから直接叩かない設計です。

- `POST /dashboard/bootstrap-link`
- `GET /dashboard/summary`
- `GET /dashboard/tasks`
- `GET /dashboard/finance-entries`
- `GET /dashboard/schedule-events`

認証は Cognito User Pool JWT です。`Authorization: Bearer <id token>` を付けて呼びます。

`bootstrap-link` は、初回ログイン時に `COGNITO#<sub>` と既存 internal user を `user-identity-links` に自動登録する補助 API です。フロントエンドはログイン後に最初にこれを実行してから一覧取得へ進みます。

現在のダッシュボード UI は次を表示します。

- task 一覧
- finance 一覧
- summary

schedule API 自体は残していますが、現在のダッシュボード UI では表示していません。

## 公開前チェック

GitHub などへ push する前に、少なくとも次を確認してください。

- `.env` を commit しない
- `cdk.out/`, `.venv/`, `tmp-home/` を commit しない
- LINE channel secret / access token / private JWK を tracked file に入れない
- 実ユーザ向けの Bearer token や AWS credential を tracked file に入れない

簡易チェック用に次のスクリプトを置いています。

```bash
bash scripts/check-no-secrets.sh
```

このスクリプトは tracked file だけを対象に、典型的な secret パターンが入っていないかを検査します。

## 前提条件

このリポジトリの検証に必要なものです。

- Python 3.12
- Docker
- AWS CLI
- AWS CDK CLI
- LINE Developers の利用権限
- AWS Bedrock / AgentCore が使える AWS アカウント

このリポジトリで確認した前提です。

- AWS Region: `ap-northeast-1`
- Bedrock model ID: `jp.anthropic.claude-sonnet-4-6`
- Python 仮想環境: ルートの `.venv`

`strands-agents` と `bedrock-agentcore` は Python 3.10 以上が必要です。Python 3.9 では依存解決できません。

## 1. LINE Official Account と Messaging API の準備

LINE 公式の Getting Started では、Messaging API を使うにはまず LINE Official Account を作成し、そのアカウントに対して Messaging API を有効化する流れになっています。2024 年 9 月 4 日以降は Messaging API channel を LINE Developers Console から直接新規作成できません。

参考:

- LINE Getting Started with Messaging API  
  https://developers.line.biz/en/docs/messaging-api/getting-started/

### 1-1. LINE Official Account を作成する

LINE 公式の手順どおりに進めます。

1. Business ID を作成する
2. LINE Official Account の情報を入力する
3. LINE Official Account Manager で作成済みアカウントを確認する

### 1-2. Messaging API を有効化する

LINE Official Account Manager 側で Messaging API を有効化すると、Messaging API channel が作成されます。

このときの注意点です。

- provider は後から簡単に付け替えられない
- channel ID と channel secret は後続手順で必要
- LINE Developers Console にログインして channel が見えていることを確認する

### 1-3. チャネル情報を控える

後続で必要になる値です。

- Channel ID
- Channel secret

`Channel secret` は Webhook 署名検証に使います。`Channel ID` は JWT の `iss` / `sub` に使います。

## 2. Assertion Signing Key を作成する

LINE の channel access token v2.1 は JWT assertion で発行します。そのために RSA 2048 / RS256 の assertion signing key が必要です。

参考:

- Issue channel access token v2.1  
  https://developers.line.biz/en/docs/messaging-api/generate-json-web-token/

### 2-1. ローカルで RSA JWK を生成する

このリポジトリには LINE 公式ドキュメントの Python / JWCrypto 例をベースにしたキー生成スクリプトを置いています。

```bash
cd /path/to/bedrock-agentcore--runtime-from-line

python3.12 -m venv .venv
source .venv/bin/activate

python -m pip install -r requirements.txt
python generate_line_signing_key.py
```

標準出力に `private key` と `public key` が出ます。

注意点です。

- private key は `.env` や Secrets Manager のような秘匿領域だけに保存する
- Git に commit しない
- screen shot や chat へ貼り付けない

### 2-2. LINE Developers Console に public key を登録する

LINE 公式ドキュメントでは、channel settings の Basic settings から assertion signing key を登録し、`kid` を取得する流れです。

やることはこれです。

1. LINE Developers Console で対象 channel を開く
2. Basic settings タブを開く
3. assertion signing key の `Register a public key` を押す
4. 生成した public JWK を貼り付ける
5. 返ってきた `kid` を控える

後で `kid` は JWT header に入れます。

## 3. JWT を生成して channel access token v2.1 を発行する

### 3-1. `.env` を用意する

`.env.example` をコピーして `.env` を作ります。

```bash
cp .env.example .env
```

`.env` に入れる値です。

```dotenv
LINE_CHANNEL_ID=1234567890
LINE_ASSERTION_SIGNING_KEY_ID=your-kid
LINE_PRIVATE_KEY_JWK={"kty":"RSA","alg":"RS256","use":"sig","e":"AQAB","n":"...","d":"...","p":"...","q":"...","dp":"...","dq":"...","qi":"..."}
LINE_CHANNEL_SECRET=your-line-channel-secret
LINE_CHANNEL_ACCESS_TOKEN=your-line-channel-access-token
AWS_REGION=ap-northeast-1
BEDROCK_MODEL_ID=jp.anthropic.claude-sonnet-4-6
```

`LINE_CHANNEL_ACCESS_TOKEN` は最初は空欄でも構いません。JWT を生成して発行した後に値を埋めます。

### 3-2. JWT を生成する

```bash
source .venv/bin/activate
python generate_jwt.py
```

このスクリプトは次の JWT を作ります。

- header:
  - `alg=RS256`
  - `typ=JWT`
  - `kid=<assertion signing key id>`
- payload:
  - `iss=<channel id>`
  - `sub=<channel id>`
  - `aud=https://api.line.me/`
  - `exp=現在時刻 + 30分以内`
  - `token_exp=30日以内`

### 3-3. channel access token v2.1 を発行する

LINE Messaging API reference に従って `POST https://api.line.me/oauth2/v2.1/token` を叩きます。

参考:

- Messaging API reference: Issue channel access token v2.1  
  https://developers.line.biz/en/reference/messaging-api/nojs/#issue-channel-access-token-v2-1

```bash
JWT_ASSERTION="<generate_jwt.py の出力>"

curl -X POST https://api.line.me/oauth2/v2.1/token \
  -H "Content-Type: application/x-www-form-urlencoded" \
  --data-urlencode "grant_type=client_credentials" \
  --data-urlencode "client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer" \
  --data-urlencode "client_assertion=${JWT_ASSERTION}"
```

レスポンス例です。

```json
{
  "access_token": "....",
  "expires_in": 2592000,
  "token_type": "Bearer",
  "key_id": "...."
}
```

発行後の運用ポイントです。

- `access_token` を `.env` と AWS Secrets Manager に保存する
- `key_id` も控えておく
- 使わなくなった token は revoke する

## 4. Secrets Manager に秘密を保存する

このリポジトリでは、LINE の秘密値は Lambda 環境変数へ直接置かず、Secrets Manager から読む前提です。

作成する secret 名です。

- `line-webhook-receiver/channel-secret`
- `line-webhook-receiver/channel-access-token`

CLI 例です。

```bash
aws secretsmanager create-secret \
  --name line-webhook-receiver/channel-secret \
  --secret-string '<LINE_CHANNEL_SECRET>' \
  --region ap-northeast-1
```

```bash
aws secretsmanager create-secret \
  --name line-webhook-receiver/channel-access-token \
  --secret-string '<LINE_CHANNEL_ACCESS_TOKEN>' \
  --region ap-northeast-1
```

既に作成済みなら `put-secret-value` で更新します。

```bash
aws secretsmanager put-secret-value \
  --secret-id line-webhook-receiver/channel-access-token \
  --secret-string '<LINE_CHANNEL_ACCESS_TOKEN>' \
  --region ap-northeast-1
```

## 5. ローカルセットアップ

### 5-1. Python 依存を入れる

```bash
cd /path/to/bedrock-agentcore--runtime-from-line

python3.12 -m venv .venv
source .venv/bin/activate

python -m pip install --upgrade pip setuptools wheel
python -m pip install -r requirements.txt
python -m pip install -r strands_agent/requirements.txt
python -m pip install -r infra/requirements.txt
```

### 5-2. AWS 環境変数を設定する

```bash
export AWS_REGION=ap-northeast-1
export AWS_DEFAULT_REGION=ap-northeast-1
export BEDROCK_MODEL_ID=jp.anthropic.claude-sonnet-4-6
```

認証確認:

```bash
aws sts get-caller-identity
```

## 6. Strands Agent のローカル検証

### 6-1. stdin/stdout の最小確認

```bash
printf '今日やることを3つに整理して' | python -m strands_agent.local_chat
```

Task/Finance tools まで有効化したい場合は、AgentCore Runtime と同様の環境変数を与えます。

```bash
export TASK_API_BASE_URL=https://example.execute-api.ap-northeast-1.amazonaws.com/prod/tasks
export FINANCE_API_BASE_URL=https://example.execute-api.ap-northeast-1.amazonaws.com/prod/finance-entries
export SCHEDULE_API_BASE_URL=https://example.execute-api.ap-northeast-1.amazonaws.com/prod/schedule-events
```

### 6-2. Docker 単体確認

```bash
docker build --platform linux/arm64 -t life-os-agent:latest -f strands_agent/Dockerfile strands_agent
```

```bash
docker run --rm -p 8080:8080 \
  -e AWS_REGION=ap-northeast-1 \
  -e AWS_DEFAULT_REGION=ap-northeast-1 \
  -e BEDROCK_MODEL_ID=jp.anthropic.claude-sonnet-4-6 \
  -e AWS_PROFILE=default \
  -v ~/.aws:/root/.aws:ro \
  life-os-agent:latest
```

別ターミナルで invocation:

```bash
curl -i -X POST http://localhost:8080/invocations \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"今日やることを3つに整理して"}'
```

## 7. Lambda ロジックのローカルテスト

```bash
python -m unittest tests/test_lambda_processor.py tests/test_runtime_app.py tests/test_task_api.py tests/test_finance_api.py tests/test_schedule_api.py tests/test_dashboard_api.py tests/test_time_tools.py
```

このテストでは次を確認しています。

- text message 受信時に AgentCore 応答を LINE reply payload に使う
- image message 受信時に LINE content API から画像を取得して S3 に保存する
- image attachment を AgentCore Runtime 向け multimodal payload に変換する
- Google Calendar facade API が create/list/update/delete を正しく変換する
- dashboard API が Cognito `sub` から internal user を解決する
- AgentCore 失敗時にフォールバック文言を返す
- non-text event は保存のみ行う
- `AGENTCORE_SESSION_NAMESPACE` を使った session ID 合成
- AgentCore Memory による短期会話メモリ

## 8. AWS CDK デプロイ

### 8-1. CDK bootstrap

未 bootstrap の環境なら先に実行します。

```bash
cd /path/to/bedrock-agentcore--runtime-from-line
source .venv/bin/activate

cdk bootstrap
```

### 8-2. synth

```bash
cdk synth
```

このリポジトリの `cdk.json` は `python infra/app.py` を実行します。ルート `.venv` の Python 3.12 を使っていることを前提にしています。

### 8-3. deploy

最初にタスク/家計簿/スケジュール側をデプロイします。

```bash
cdk deploy TaskManagementStack \
  --parameters InitialUserId=life-os-user-001 \
  --parameters InitialUserDisplayName=kuracchi \
  --parameters InitialLineUserId=Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx \
  --parameters GoogleCalendarClientId=149215056848-nt9j55glaeir1852p48em6pka628dhd5.apps.googleusercontent.com
```

次に AgentCore Runtime と LINE webhook 側をデプロイします。

```bash
cdk deploy LineWebhookReceiverStack
```

最後にダッシュボードをデプロイします。

```bash
cdk deploy DashboardStack
```

`DashboardStack` には Cognito Hosted UI domain prefix parameter があります。既定値が競合したら変更します。

```bash
cdk deploy DashboardStack \
  --parameters DashboardCognitoDomainPrefix=life-os-dashboard-yourname
```

このスタックでは `DockerImageAsset` を使っているため、`cdk deploy` 時に次が自動で行われます。

- `strands_agent/` を build
- CDK asset 用 ECR に push
- AgentCore Runtime に image URI を反映

デプロイ後の主な output:

- `LineWebhookUrl`
- `LineContentBucketName`
- `LifeOsAgentCoreRuntimeArn`
- `LifeOsAgentCoreRuntimeId`
- `LifeOsAgentCoreRuntimeVersion`
- `TaskManagementApiBaseUrl`
- `FinanceEntriesApiBaseUrl`
- `ScheduleEventsApiBaseUrl`
- `DashboardUrl`
- `DashboardApiBaseUrl`
- `DashboardCognitoUserPoolId`
- `DashboardCognitoUserPoolClientId`
- `DashboardCognitoHostedUiBaseUrl`

### 8-4. ダッシュボード更新時の注意

`TaskManagementStack` と `DashboardStack` の間で cross-stack 参照がある変更をしている最中は、通常 deploy だと依存 stack の更新順で詰まることがあります。

ダッシュボードだけ更新したい時は、必要に応じて次を使います。

```bash
cdk deploy DashboardStack --exclusively
```

## 9. LINE Webhook を設定する

### 9-1. Webhook URL を設定する

CloudFormation output の `LineWebhookUrl` を LINE Developers Console の Messaging API タブに設定します。

URL 例:

```text
https://xxxxxxxxxx.execute-api.ap-northeast-1.amazonaws.com/prod/line/webhook
```

### 9-2. Use webhook を有効にする

Messaging API タブで `Use webhook` を有効化します。

### 9-3. Webhook URL の確認を行う

LINE 公式ドキュメントでは、Console の `Verify` ボタンで確認用 Webhook を送る手順が案内されています。

参考:

- Verify webhook signature  
  https://developers.line.biz/en/docs/messaging-api/verify-webhook-signature/

このリポジトリの `lambda_ingress` は、`x-line-signature` を channel secret で HMAC-SHA256 検証しているため、署名不一致なら 401 を返します。

### 9-4. API から Webhook endpoint test を叩く

Messaging API reference には `POST /v2/bot/channel/webhook/test` もあります。Bearer token で webhook endpoint のテストができます。

参考:

- Messaging API reference: Test webhook endpoint  
  https://developers.line.biz/en/reference/messaging-api/nojs/#test-webhook-endpoint

## 10. ダッシュボードの初期セットアップ

### 10-1. Cognito User Pool に管理者ユーザを作る

初期状態では self sign-up は無効です。管理者が User Pool に 1 ユーザを作成します。

```bash
aws cognito-idp admin-create-user \
  --user-pool-id <DashboardCognitoUserPoolId> \
  --username your-email@example.com \
  --user-attributes Name=email,Value=your-email@example.com Name=email_verified,Value=true \
  --temporary-password 'TempPassword123!' \
  --message-action SUPPRESS \
  --region ap-northeast-1
```

初回パスワード変更 UI はまだ作っていないため、ダッシュボードへそのままログインしたい場合は恒久パスワードを設定します。

```bash
aws cognito-idp admin-set-user-password \
  --user-pool-id <DashboardCognitoUserPoolId> \
  --username your-email@example.com \
  --password 'YourStrongPassword123!' \
  --permanent \
  --region ap-northeast-1
```

### 10-2. Dashboard にログインする

- `DashboardUrl` を開く
- Cognito Hosted UI でログインする
- 初回ログイン時は `/dashboard/bootstrap-link` が自動で走り、`COGNITO#<sub>` と既存 internal user が紐付く

### 10-3. Dashboard の表示内容

現在の Dashboard では次を表示します。

- summary
- task 一覧
- finance 一覧

task と finance の日時表示は `yyyy/mm/dd (w) HH:MM` に揃えています。

## 11. デプロイ後の確認

### 10-1. AgentCore Runtime の状態確認

```bash
aws bedrock-agentcore-control get-agent-runtime \
  --agent-runtime-id <LifeOsAgentCoreRuntimeId> \
  --region ap-northeast-1
```

```bash
aws bedrock-agentcore-control get-agent-runtime-endpoint \
  --agent-runtime-id <LifeOsAgentCoreRuntimeId> \
  --endpoint-name DEFAULT \
  --region ap-northeast-1
```

### 10-2. Runtime を直接叩く

新しい `runtimeSessionId` で疎通確認できます。

```bash
aws bedrock-agentcore invoke-agent-runtime \
  --agent-runtime-arn <LifeOsAgentCoreRuntimeArn> \
  --runtime-session-id test-session-v8-20260509-000000001 \
  --content-type application/json \
  --accept application/json \
  --payload '{"prompt":"こんにちは","identity":{"providerType":"line","providerUserId":"Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"}}' \
  /tmp/agentcore-output.json \
  --region ap-northeast-1
```

```bash
cat /tmp/agentcore-output.json
```

### 10-3. LINE から実際にメッセージを送る

確認ポイントです。

- incoming が DynamoDB に保存される
- AgentCore 応答が LINE に返る
- outgoing も DynamoDB に保存される
- image message の場合は S3 にも保存される

```bash
aws dynamodb scan \
  --table-name line-conversation-events \
  --max-items 10 \
  --region ap-northeast-1
```

## 12. AWS インフラの詳細解説

### API Gateway

- パスは `POST /line/webhook`
- LINE Platform からの受信口
- ルーティング先は `line-webhook-receiver`

Dashboard 側は別 API Gateway を使います。

- パスは `/dashboard/*`
- Cognito User Pool authorizer で保護
- ブラウザから直接使う read-only API

### Lambda1: `line-webhook-receiver`

役割です。

- `x-line-signature` を取得
- request body をそのまま HMAC-SHA256 検証
- 有効な webhook のみ Lambda2 へ委譲

実装上の重要点です。

- 署名前に body を JSON parse しない
- body の文字列をそのまま検証する
- 署名不一致なら webhook を処理しない

### Lambda2: `line-webhook-processor`

役割です。

- incoming イベントを DynamoDB へ保存
- text message はそのまま AgentCore Runtime を同期呼び出し
- image message は LINE content API から取得して S3 保存後に AgentCore Runtime を同期呼び出し
- Agent 応答またはフォールバックを LINE Reply API へ送る
- outgoing イベントを DynamoDB へ保存

非 text/image event の扱いです。

- スタンプ、follow などは保存のみ
- LINE 返信はしない

### DynamoDB `line-conversation-events`

テーブル設計:

- partition key: `pk`
- sort key: `sk`

レコード例です。

- incoming:
  - `pk=USER#<line_user_id>`
  - `sk=TS#<timestamp>#incoming#<webhook_event_id>`
- outgoing:
  - `pk=USER#<line_user_id>`
  - `sk=TS#<timestamp>#outgoing#<webhook_event_id>`

保存している代表項目です。

- `event_kind`
- `webhook_event_id`
- `message_type`
- `line_message_id`
- `content_provider_type`
- `content_type`
- `s3_bucket`
- `s3_key`
- `text`
- `source_type`
- `line_user_id`
- `request_id`
- `created_at`

### AgentCore Runtime

Runtime 側の設定です。

- 実行コンテナ: `strands_agent/`
- protocol: `HTTP`
- network mode: `PUBLIC`
- session idle timeout: 900 秒
- max lifetime: 3600 秒
- model: `jp.anthropic.claude-sonnet-4-6`

`DockerImageAsset` を使っているため、専用手動 push は不要です。

### Strands Agent

Agent の現在の役割です。

- 生活 OS 向けの汎用日本語会話アシスタント
- 家計、予定、健康、買い物、タスク整理など幅広い生活相談
- 画像を読み取ってタスク化、家計簿記録、スケジュール登録に繋げられる
- Task API、Finance API、Schedule API を caller identity 付き tool 経由で呼び出せる
- 相対日付の解釈前に現在日時取得 tool を使える
- `task-management`、`money-management`、`schedule-management` の AgentSkills を使える

### Session 設計

会話継続には `LINE userId` を使います。

現在の実装では、環境変数 `AGENTCORE_SESSION_NAMESPACE` を足して session id を生成し、同じ ID を AgentCore Memory の session id にも使います。

例:

```text
<LINE userId>:v8
```

runtime 側では AgentCore Memory の short-term memory を手動で使います。

- AgentCore Runtime SDK では session id を `context.session_id` から取得する
- 推論前に `list_events` で直近履歴を読む
- 取得した履歴を Strands の `messages` に復元する
- 推論後に user / assistant の発話を `create_event` で保存する
- `actor_id` は `line:<LINE userId>` を使う

この仕組みを入れている理由です。

- Runtime 更新後に古い session プロセスや memory 文脈が残っている場合の切り分け
- 削除確認や follow-up の `はい` / `いいえ` を同一会話として扱うため
- セッションを意図的に切り替えたい場合の逃げ道

## 13. IAM のポイント

AgentCore Runtime 実行ロールには次の権限が必要です。

- `ecr:GetAuthorizationToken`
- `ecr:BatchGetImage`
- `ecr:GetDownloadUrlForLayer`
- `logs:CreateLogGroup`
- `logs:CreateLogStream`
- `logs:PutLogEvents`
- `bedrock:InvokeModel`
- `bedrock:InvokeModelWithResponseStream`

Lambda2 側には次の権限が必要です。

- `bedrock-agentcore:InvokeAgentRuntime`
- 対象は runtime 本体 ARN と `runtime-endpoint/*`

この `runtime-endpoint/*` が抜けていると、`AccessDeniedException` になります。

Dashboard Lambda 側には次の権限が必要です。

- `tasks`, `finance-entries`, `users`, `user-identity-links` の read
- `user-identity-links` への `PutItem`。初回 `bootstrap-link` 用
- Google Calendar secret の read

## 14. ログと監視

### Lambda1 ログ

見るポイントです。

- 署名不一致が起きていないか
- `processor lambda failed` が出ていないか

### Lambda2 ログ

見るポイントです。

- `AgentCore invocation failed`
- `LINE reply API failed`
- `runtime_session_id`

```bash
aws logs tail /aws/lambda/line-webhook-processor --since 10m --follow --region ap-northeast-1
```

### AgentCore Runtime ログ

```bash
aws logs describe-log-groups \
  --log-group-name-prefix /aws/bedrock-agentcore \
  --region ap-northeast-1
```

```bash
aws logs tail <agentcore-log-group> --since 10m --follow --region ap-northeast-1
```

Dashboard API のログ:

```bash
aws logs tail /aws/lambda/dashboard-read-api-handler --since 10m --follow --region ap-northeast-1
```

## 15. よくある詰まりどころ

### `strands-agents` が install できない

原因:

- Python 3.9 を使っている

対処:

- Python 3.12 の venv を作り直す

### Bedrock の model ID で `on-demand throughput isn’t supported`

原因:

- `ap-northeast-1` で on-demand 非対応の model ID を指定している

対処:

- このリポジトリでは `jp.anthropic.claude-sonnet-4-6` を使用する

### `InvokeAgentRuntime` が `AccessDenied`

原因:

- Lambda2 の IAM に `runtime-endpoint/*` がない

対処:

- `bedrock-agentcore:InvokeAgentRuntime` の resource に endpoint ARN も含める

### Runtime 更新後も古いモデル ID で動いている

原因:

- 既存 session が残っている

対処:

- `AGENTCORE_SESSION_NAMESPACE` を更新して新 session に切り替える
- または idle timeout 経過を待つ

## 15. セキュリティ上の注意

このリポジトリを公開する前提で、次のルールを守るべきです。

- `.env` を commit しない
- private JWK を commit しない
- channel secret を commit しない
- channel access token を commit しない
- `cdk.out/`, `.venv/`, `tmp-home/` を commit しない
- ログに本文全文や token を出さない

もし秘密が漏れた可能性がある場合は、次を実施します。

1. LINE channel secret を再発行する
2. channel access token を revoke / 再発行する
3. Secrets Manager の値を更新する
4. 再デプロイする

## 16. 今後の拡張候補

- DynamoDB を読み側でも使って会話履歴を補強する
- 家計簿の集計 API を追加する
- 予定管理の tool を追加する
- `runtime_session_id` を DynamoDB outgoing にも保存する
- CloudWatch metrics / alarms を追加する
- CI から `cdk deploy` できるようにする

## 参考資料

- LINE Getting Started with Messaging API  
  https://developers.line.biz/en/docs/messaging-api/getting-started/
- LINE Issue channel access token v2.1  
  https://developers.line.biz/en/docs/messaging-api/generate-json-web-token/
- LINE Verify webhook signature  
  https://developers.line.biz/en/docs/messaging-api/verify-webhook-signature/
- LINE Receive messages (webhook)  
  https://developers.line.biz/en/docs/messaging-api/receiving-messages/
- LINE Messaging API reference  
  https://developers.line.biz/en/reference/messaging-api/nojs/
- AWS CloudFormation `AWS::BedrockAgentCore::Runtime`  
  https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-bedrockagentcore-runtime.html
- AWS AgentCore Runtime versioning and endpoints  
  https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agent-runtime-versioning.html
- AWS CLI `get-agent-runtime`  
  https://docs.aws.amazon.com/cli/latest/reference/bedrock-agentcore-control/get-agent-runtime.html
- AWS CLI `get-agent-runtime-endpoint`  
  https://docs.aws.amazon.com/goto/aws-cli/bedrock-agentcore-control-2023-06-05/GetAgentRuntimeEndpoint


## Webサイト更新 API

Strands Agent から並木サイトの定型コンテンツを更新するための API を追加しました。

- `POST /website-updates`
- `GET /website-updates`
- `GET /website-updates/{requestId}`
- `POST /website-updates/{requestId}/approve`
- `POST /website-updates/{requestId}/reject`

この API は管理者ユーザーだけが利用でき、GitHub 上の `site-content/site.json` を更新する前提です。
