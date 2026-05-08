from aws_cdk import BundlingOptions, CfnOutput, CfnResource, Duration, Stack
from aws_cdk import aws_apigateway as apigateway
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_s3 as s3
from constructs import Construct


class LineWebhookReceiverStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        task_api_base_url: str,
        finance_api_base_url: str,
        schedule_api_base_url: str,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        def bundled_python_asset(path: str) -> lambda_.Code:
            return lambda_.Code.from_asset(
                path,
                bundling=BundlingOptions(
                    image=lambda_.Runtime.PYTHON_3_12.bundling_image,
                    command=[
                        "bash",
                        "-lc",
                        "pip install -r requirements.txt -t /asset-output && cp -au . /asset-output",
                    ],
                ),
            )

        channel_secret = secretsmanager.Secret.from_secret_name_v2(
            self,
            "LineChannelSecret",
            "line-webhook-receiver/channel-secret",
        )
        channel_access_token = secretsmanager.Secret.from_secret_name_v2(
            self,
            "LineChannelAccessToken",
            "line-webhook-receiver/channel-access-token",
        )

        conversation_table = dynamodb.Table(
            self,
            "LineConversationEventsTable",
            table_name="line-conversation-events",
            partition_key=dynamodb.Attribute(
                name="pk",
                type=dynamodb.AttributeType.STRING,
            ),
            sort_key=dynamodb.Attribute(
                name="sk",
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )

        line_content_bucket = s3.Bucket(
            self,
            "LineContentBucket",
            bucket_name=None,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            lifecycle_rules=[
                s3.LifecycleRule(
                    expiration=Duration.days(90),
                )
            ],
        )

        agent_image = ecr_assets.DockerImageAsset(
            self,
            "LifeOsAgentRuntimeImage",
            directory="strands_agent",
            platform=ecr_assets.Platform.LINUX_ARM64,
        )

        agentcore_runtime_role = iam.Role(
            self,
            "LifeOsAgentCoreRuntimeRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock-agentcore.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": Stack.of(self).account},
                    "ArnLike": {
                        "aws:SourceArn": f"arn:aws:bedrock-agentcore:{Stack.of(self).region}:{Stack.of(self).account}:*"
                    },
                },
            ),
        )
        agent_image.repository.grant_pull(agentcore_runtime_role)
        agentcore_runtime_role.add_to_policy(
            iam.PolicyStatement(
                actions=["ecr:GetAuthorizationToken"],
                resources=["*"],
            )
        )
        agentcore_runtime_role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "logs:CreateLogGroup",
                    "logs:CreateLogStream",
                    "logs:DescribeLogGroups",
                    "logs:DescribeLogStreams",
                    "logs:PutLogEvents",
                ],
                resources=["*"],
            )
        )
        agentcore_runtime_role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:InvokeModelWithResponseStream",
                ],
                resources=[
                    "arn:aws:bedrock:*::foundation-model/*",
                    f"arn:aws:bedrock:{Stack.of(self).region}:{Stack.of(self).account}:*",
                ],
            )
        )
        line_content_bucket.grant_read(agentcore_runtime_role)

        agentcore_memory = CfnResource(
            self,
            "LifeOsAgentCoreMemory",
            type="AWS::BedrockAgentCore::Memory",
            properties={
                "Name": "LifeOsAssistantMemory",
                "Description": "Short-term memory for the Life OS LINE assistant.",
                "EventExpiryDuration": 30,
                "Tags": {
                    "Application": "life-os-assistant",
                    "Purpose": "conversation-memory",
                },
            },
        )
        agentcore_memory_arn = agentcore_memory.get_att("MemoryArn").to_string()
        agentcore_memory_id = agentcore_memory.get_att("MemoryId").to_string()
        agentcore_runtime_role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "bedrock-agentcore:CreateEvent",
                    "bedrock-agentcore:GetEvent",
                    "bedrock-agentcore:ListEvents",
                    "bedrock-agentcore:ListSessions",
                ],
                resources=[agentcore_memory_arn],
            )
        )

        agentcore_runtime = CfnResource(
            self,
            "LifeOsAgentCoreRuntime",
            type="AWS::BedrockAgentCore::Runtime",
            properties={
                "AgentRuntimeName": "LifeOsAssistantRuntime",
                "Description": "Strands Agents runtime for Life OS LINE assistant.",
                "AgentRuntimeArtifact": {
                    "ContainerConfiguration": {
                        "ContainerUri": agent_image.image_uri,
                    }
                },
                "NetworkConfiguration": {
                    "NetworkMode": "PUBLIC",
                },
                "ProtocolConfiguration": "HTTP",
                "RoleArn": agentcore_runtime_role.role_arn,
                "EnvironmentVariables": {
                    "AGENT_APP_NAME": "life-os-japanese-assistant",
                    "AWS_REGION": Stack.of(self).region,
                    "BEDROCK_MODEL_ID": "jp.anthropic.claude-sonnet-4-6",
                    "TASK_API_BASE_URL": task_api_base_url,
                    "FINANCE_API_BASE_URL": finance_api_base_url,
                    "SCHEDULE_API_BASE_URL": schedule_api_base_url,
                    "LINE_CONTENT_BUCKET_NAME": line_content_bucket.bucket_name,
                    "AGENTCORE_MEMORY_ID": agentcore_memory_id,
                    "AGENTCORE_MEMORY_REGION": Stack.of(self).region,
                    "AGENTCORE_MEMORY_MAX_EVENTS": "10",
                    "AGENTCORE_MEMORY_DEBUG": "false",
                },
                "LifecycleConfiguration": {
                    "IdleRuntimeSessionTimeout": 900,
                    "MaxLifetime": 3600,
                },
            },
        )
        default_policy = agentcore_runtime_role.node.try_find_child("DefaultPolicy")
        if default_policy is not None:
            policy_resource = default_policy.node.default_child
            if policy_resource is not None:
                agentcore_runtime.add_dependency(policy_resource)
        agentcore_runtime_arn = agentcore_runtime.get_att("AgentRuntimeArn").to_string()
        agentcore_runtime_id = agentcore_runtime.get_att("AgentRuntimeId").to_string()
        agentcore_runtime_version = agentcore_runtime.get_att("AgentRuntimeVersion").to_string()

        processor_function = lambda_.Function(
            self,
            "LineWebhookProcessorFunction",
            function_name="line-webhook-processor",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.main",
            code=bundled_python_asset("infra/lambda_processor"),
            timeout=Duration.seconds(29),
            environment={
                "LINE_CHANNEL_ACCESS_TOKEN_NAME": channel_access_token.secret_name,
                "CONVERSATION_TABLE_NAME": conversation_table.table_name,
                "AGENTCORE_RUNTIME_ARN": agentcore_runtime_arn,
                "AGENTCORE_RUNTIME_ID": agentcore_runtime_id,
                "AGENTCORE_AWS_REGION": Stack.of(self).region,
                "AGENTCORE_FALLBACK_REPLY_TEXT": "今は応答を生成できませんでした。少し時間をおいてもう一度送ってください。",
                "AGENTCORE_IMAGE_PROMPT": "この画像を解析し、必要に応じてタスク管理や家計簿管理の tool を使ってください。曖昧なら確認質問を1つだけ返してください。",
                "AGENTCORE_SESSION_NAMESPACE": "v8",
                "LINE_CONTENT_BUCKET_NAME": line_content_bucket.bucket_name,
            },
        )
        channel_access_token.grant_read(processor_function)
        conversation_table.grant_write_data(processor_function)
        line_content_bucket.grant_put(processor_function)
        processor_function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock-agentcore:InvokeAgentRuntime"],
                resources=[
                    agentcore_runtime_arn,
                    f"{agentcore_runtime_arn}/runtime-endpoint/*",
                ],
            )
        )

        webhook_handler = lambda_.Function(
            self,
            "LineWebhookReceiverFunction",
            function_name="line-webhook-receiver",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.main",
            code=bundled_python_asset("infra/lambda_ingress"),
            timeout=Duration.seconds(29),
            environment={
                "LINE_CHANNEL_SECRET_NAME": channel_secret.secret_name,
                "PROCESSOR_FUNCTION_NAME": processor_function.function_name,
            },
        )
        channel_secret.grant_read(webhook_handler)
        processor_function.grant_invoke(webhook_handler)

        api = apigateway.RestApi(
            self,
            "LineWebhookReceiverApi",
            rest_api_name="line-webhook-receiver-api",
            description="Webhook endpoint for receiving LINE Messaging API events.",
            deploy_options=apigateway.StageOptions(stage_name="prod"),
        )

        line_resource = api.root.add_resource("line")
        webhook_resource = line_resource.add_resource("webhook")
        webhook_resource.add_method(
            "POST",
            apigateway.LambdaIntegration(webhook_handler),
        )

        CfnOutput(
            self,
            "LineWebhookUrl",
            value=f"{api.url}line/webhook",
            description="Webhook URL to configure in the LINE Developers Console.",
        )
        CfnOutput(
            self,
            "LineChannelSecretName",
            value=channel_secret.secret_name,
            description="Secrets Manager secret name for the LINE channel secret.",
        )
        CfnOutput(
            self,
            "LineChannelAccessTokenName",
            value=channel_access_token.secret_name,
            description="Secrets Manager secret name for the LINE channel access token.",
        )
        CfnOutput(
            self,
            "LineConversationEventsTableName",
            value=conversation_table.table_name,
            description="DynamoDB table name for LINE conversation events.",
        )
        CfnOutput(
            self,
            "LifeOsAgentCoreMemoryArn",
            value=agentcore_memory_arn,
            description="AgentCore Memory ARN for conversation state.",
        )
        CfnOutput(
            self,
            "LifeOsAgentCoreMemoryId",
            value=agentcore_memory_id,
            description="AgentCore Memory ID for conversation state.",
        )
        CfnOutput(
            self,
            "LineContentBucketName",
            value=line_content_bucket.bucket_name,
            description="S3 bucket name for LINE image content uploads.",
        )
        CfnOutput(
            self,
            "LifeOsAgentRuntimeImageUri",
            value=agent_image.image_uri,
            description="CDK-published image URI for the Strands AgentCore runtime image.",
        )
        CfnOutput(
            self,
            "LifeOsAgentCoreRuntimeArn",
            value=agentcore_runtime_arn,
            description="AgentCore Runtime ARN for Lambda invocation.",
        )
        CfnOutput(
            self,
            "LifeOsAgentCoreRuntimeId",
            value=agentcore_runtime_id,
            description="AgentCore Runtime ID.",
        )
        CfnOutput(
            self,
            "LifeOsAgentCoreRuntimeVersion",
            value=agentcore_runtime_version,
            description="Current AgentCore Runtime version.",
        )
