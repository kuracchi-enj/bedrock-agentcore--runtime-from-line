from aws_cdk import CfnOutput, CfnParameter, Duration, Stack
from aws_cdk import aws_apigateway as apigateway
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3deploy
from constructs import Construct


class DashboardStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        task_management_stack,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        cognito_domain_prefix = CfnParameter(
            self,
            "DashboardCognitoDomainPrefix",
            type="String",
            default="life-os-dashboard-kuracchi",
            description="Globally unique Cognito hosted UI domain prefix for the dashboard.",
        )

        dashboard_bucket = s3.Bucket(
            self,
            "DashboardBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
        )

        origin_access_control = cloudfront.S3OriginAccessControl(
            self,
            "DashboardOriginAccessControl",
            signing=cloudfront.Signing.SIGV4_ALWAYS,
        )

        distribution = cloudfront.Distribution(
            self,
            "DashboardDistribution",
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(
                    dashboard_bucket,
                    origin_access_control=origin_access_control,
                ),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
            ),
            error_responses=[
                cloudfront.ErrorResponse(
                    http_status=403,
                    response_http_status=200,
                    response_page_path="/index.html",
                    ttl=Duration.seconds(0),
                ),
                cloudfront.ErrorResponse(
                    http_status=404,
                    response_http_status=200,
                    response_page_path="/index.html",
                    ttl=Duration.seconds(0),
                ),
            ],
        )

        dashboard_base_url = f"https://{distribution.distribution_domain_name}"

        user_pool = cognito.UserPool(
            self,
            "DashboardUserPool",
            self_sign_up_enabled=False,
            sign_in_aliases=cognito.SignInAliases(email=True),
            auto_verify=cognito.AutoVerifiedAttrs(email=True),
            standard_attributes=cognito.StandardAttributes(
                email=cognito.StandardAttribute(required=True, mutable=True),
            ),
        )

        user_pool_client = user_pool.add_client(
            "DashboardUserPoolClient",
            auth_flows=cognito.AuthFlow(user_password=True, user_srp=True),
            generate_secret=False,
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[
                    cognito.OAuthScope.OPENID,
                    cognito.OAuthScope.EMAIL,
                    cognito.OAuthScope.PROFILE,
                ],
                callback_urls=[dashboard_base_url],
                logout_urls=[dashboard_base_url],
            ),
            prevent_user_existence_errors=True,
            supported_identity_providers=[
                cognito.UserPoolClientIdentityProvider.COGNITO,
            ],
        )

        user_pool_domain = user_pool.add_domain(
            "DashboardUserPoolDomain",
            cognito_domain=cognito.CognitoDomainOptions(
                domain_prefix=cognito_domain_prefix.value_as_string,
            ),
        )

        dashboard_api_function = lambda_.Function(
            self,
            "DashboardApiFunction",
            function_name="dashboard-read-api-handler",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="lambda_dashboard_api.handler.main",
            code=lambda_.Code.from_asset("infra"),
            timeout=Duration.seconds(29),
            environment={
                "TASK_TABLE_NAME": task_management_stack.task_table.table_name,
                "TASKS_USER_CREATED_AT_INDEX_NAME": "user_id-created_at-index",
                "FINANCE_TABLE_NAME": task_management_stack.finance_table.table_name,
                "FINANCE_USER_TRANSACTION_AT_INDEX_NAME": "user_id-transaction_at-index",
                "USERS_TABLE_NAME": task_management_stack.users_table.table_name,
                "USER_IDENTITY_LINKS_TABLE_NAME": task_management_stack.user_identity_links_table.table_name,
                "GOOGLE_CLIENT_ID": task_management_stack.google_calendar_client_id,
                "GOOGLE_CLIENT_SECRET_SECRET_NAME": task_management_stack.google_client_secret.secret_name,
                "GOOGLE_REFRESH_TOKEN_SECRET_NAME": task_management_stack.google_refresh_token.secret_name,
                "GOOGLE_CALENDAR_ID": task_management_stack.google_calendar_id,
                "GOOGLE_TOKEN_URL": "https://oauth2.googleapis.com/token",
                "GOOGLE_CALENDAR_API_BASE_URL": "https://www.googleapis.com/calendar/v3",
                "DASHBOARD_DEFAULT_INTERNAL_USER_ID": task_management_stack.initial_user_id,
                "DASHBOARD_CORS_ALLOW_ORIGIN": dashboard_base_url,
            },
        )
        task_management_stack.task_table.grant_read_data(dashboard_api_function)
        task_management_stack.finance_table.grant_read_data(dashboard_api_function)
        task_management_stack.users_table.grant_read_data(dashboard_api_function)
        task_management_stack.user_identity_links_table.grant_read_write_data(dashboard_api_function)
        task_management_stack.google_client_secret.grant_read(dashboard_api_function)
        task_management_stack.google_refresh_token.grant_read(dashboard_api_function)

        dashboard_api = apigateway.RestApi(
            self,
            "DashboardApi",
            rest_api_name="life-os-dashboard-api",
            description="Read-only dashboard API for tasks, finance entries, and schedules.",
            deploy_options=apigateway.StageOptions(stage_name="prod"),
            default_cors_preflight_options=apigateway.CorsOptions(
                allow_origins=apigateway.Cors.ALL_ORIGINS,
                allow_methods=["GET", "POST", "OPTIONS"],
                allow_headers=["Content-Type", "Authorization"],
            ),
        )
        dashboard_api.add_gateway_response(
            "DashboardApiDefault4xxGatewayResponse",
            type=apigateway.ResponseType.DEFAULT_4_XX,
            response_headers={
                "Access-Control-Allow-Origin": f"'{dashboard_base_url}'",
                "Access-Control-Allow-Headers": "'Content-Type,Authorization'",
                "Access-Control-Allow-Methods": "'GET,POST,OPTIONS'",
            },
        )
        dashboard_api.add_gateway_response(
            "DashboardApiDefault5xxGatewayResponse",
            type=apigateway.ResponseType.DEFAULT_5_XX,
            response_headers={
                "Access-Control-Allow-Origin": f"'{dashboard_base_url}'",
                "Access-Control-Allow-Headers": "'Content-Type,Authorization'",
                "Access-Control-Allow-Methods": "'GET,POST,OPTIONS'",
            },
        )

        authorizer = apigateway.CognitoUserPoolsAuthorizer(
            self,
            "DashboardApiAuthorizer",
            cognito_user_pools=[user_pool],
        )

        dashboard_integration = apigateway.LambdaIntegration(dashboard_api_function)
        dashboard_resource = dashboard_api.root.add_resource("dashboard")
        bootstrap_link_resource = dashboard_resource.add_resource("bootstrap-link")
        tasks_resource = dashboard_resource.add_resource("tasks")
        finance_resource = dashboard_resource.add_resource("finance-entries")
        schedule_resource = dashboard_resource.add_resource("schedule-events")
        summary_resource = dashboard_resource.add_resource("summary")

        bootstrap_link_resource.add_method(
            "POST",
            dashboard_integration,
            authorization_type=apigateway.AuthorizationType.COGNITO,
            authorizer=authorizer,
        )
        tasks_resource.add_method(
            "GET",
            dashboard_integration,
            authorization_type=apigateway.AuthorizationType.COGNITO,
            authorizer=authorizer,
        )
        finance_resource.add_method(
            "GET",
            dashboard_integration,
            authorization_type=apigateway.AuthorizationType.COGNITO,
            authorizer=authorizer,
        )
        schedule_resource.add_method(
            "GET",
            dashboard_integration,
            authorization_type=apigateway.AuthorizationType.COGNITO,
            authorizer=authorizer,
        )
        summary_resource.add_method(
            "GET",
            dashboard_integration,
            authorization_type=apigateway.AuthorizationType.COGNITO,
            authorizer=authorizer,
        )

        config_js = "\n".join(
            [
                "window.LIFE_OS_CONFIG = {",
                f'  dashboardApiBaseUrl: "{dashboard_api.url}dashboard",',
                f'  cognitoDomainBaseUrl: "{user_pool_domain.base_url()}",',
                f'  cognitoUserPoolId: "{user_pool.user_pool_id}",',
                f'  cognitoClientId: "{user_pool_client.user_pool_client_id}",',
                f'  region: "{Stack.of(self).region}",',
                f'  redirectUri: "{dashboard_base_url}",',
                "};",
            ]
        )

        s3deploy.BucketDeployment(
            self,
            "DashboardDeployment",
            destination_bucket=dashboard_bucket,
            distribution=distribution,
            distribution_paths=["/*"],
            sources=[
                s3deploy.Source.asset("frontend"),
                s3deploy.Source.data("config.js", config_js),
            ],
        )

        self.dashboard_url = dashboard_base_url
        self.dashboard_api_base_url = f"{dashboard_api.url}dashboard"

        CfnOutput(
            self,
            "DashboardUrl",
            value=self.dashboard_url,
            description="CloudFront URL for the Life OS dashboard.",
        )
        CfnOutput(
            self,
            "DashboardApiBaseUrl",
            value=self.dashboard_api_base_url,
            description="Base URL for the dashboard read API.",
        )
        CfnOutput(
            self,
            "DashboardBucketName",
            value=dashboard_bucket.bucket_name,
            description="S3 bucket name containing dashboard static assets.",
        )
        CfnOutput(
            self,
            "DashboardDistributionId",
            value=distribution.distribution_id,
            description="CloudFront distribution ID for the dashboard.",
        )
        CfnOutput(
            self,
            "DashboardCognitoUserPoolId",
            value=user_pool.user_pool_id,
            description="Cognito User Pool ID for dashboard authentication.",
        )
        CfnOutput(
            self,
            "DashboardCognitoUserPoolClientId",
            value=user_pool_client.user_pool_client_id,
            description="Cognito User Pool Client ID for dashboard authentication.",
        )
        CfnOutput(
            self,
            "DashboardCognitoHostedUiBaseUrl",
            value=user_pool_domain.base_url(),
            description="Hosted UI base URL for the dashboard Cognito User Pool domain.",
        )
