from aws_cdk import CfnOutput, CfnParameter, CustomResource, Duration, Stack
from aws_cdk import aws_apigateway as apigateway
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import custom_resources as cr
from constructs import Construct


class TaskManagementStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        initial_user_id = CfnParameter(
            self,
            'InitialUserId',
            type='String',
            description='Internal user ID for the initial seeded user.',
        )
        initial_user_display_name = CfnParameter(
            self,
            'InitialUserDisplayName',
            type='String',
            description='Display name for the initial seeded user.',
        )
        initial_line_user_id = CfnParameter(
            self,
            'InitialLineUserId',
            type='String',
            description='LINE userId to link to the initial seeded user.',
        )
        google_calendar_client_id = CfnParameter(
            self,
            'GoogleCalendarClientId',
            type='String',
            default='149215056848-nt9j55glaeir1852p48em6pka628dhd5.apps.googleusercontent.com',
            description='OAuth client ID for Google Calendar API access.',
        )
        google_calendar_id = CfnParameter(
            self,
            'GoogleCalendarId',
            type='String',
            default='primary',
            description="Target Google Calendar ID. Use primary for the authenticated user's primary calendar.",
        )
        google_client_secret_secret_name = CfnParameter(
            self,
            'GoogleClientSecretSecretName',
            type='String',
            default='google-calendar/client-secret',
            description='Secrets Manager secret name containing the Google OAuth client secret.',
        )
        google_refresh_token_secret_name = CfnParameter(
            self,
            'GoogleRefreshTokenSecretName',
            type='String',
            default='google-calendar/refresh-token',
            description='Secrets Manager secret name containing the Google OAuth refresh token.',
        )
        website_github_repo_owner = CfnParameter(
            self,
            'WebsiteGithubRepoOwner',
            type='String',
            default='kuracchi-enj',
            description='GitHub owner for the website content repository.',
        )
        website_github_repo_name = CfnParameter(
            self,
            'WebsiteGithubRepoName',
            type='String',
            default='namiki_web_site',
            description='GitHub repository name for the website content repository.',
        )
        website_github_repo_branch = CfnParameter(
            self,
            'WebsiteGithubRepoBranch',
            type='String',
            default='main',
            description='Branch to update in the website content repository.',
        )
        website_github_content_path = CfnParameter(
            self,
            'WebsiteGithubContentPath',
            type='String',
            default='site-content/site.json',
            description='Path to the structured website content JSON file in the website repository.',
        )
        website_github_deploy_workflow = CfnParameter(
            self,
            'WebsiteGithubDeployWorkflow',
            type='String',
            default='',
            description='Optional GitHub Actions workflow file name to dispatch after publishing website changes.',
        )
        website_github_token_secret_name = CfnParameter(
            self,
            'WebsiteGithubTokenSecretName',
            type='String',
            default='website-content/github-token',
            description='Secrets Manager secret name containing the GitHub token used to publish website updates.',
        )

        self.initial_user_id = initial_user_id.value_as_string
        self.google_calendar_client_id = google_calendar_client_id.value_as_string
        self.google_calendar_id = google_calendar_id.value_as_string
        self.google_client_secret_secret_name = google_client_secret_secret_name.value_as_string
        self.google_refresh_token_secret_name = google_refresh_token_secret_name.value_as_string

        shared_lambda_layer = lambda_.LayerVersion(
            self,
            'LifeOsSharedLambdaLayer',
            compatible_runtimes=[lambda_.Runtime.PYTHON_3_12],
            code=lambda_.Code.from_asset('infra/lambda_shared'),
            description='Shared helpers for Life OS Lambda handlers.',
        )
        self.shared_lambda_layer = shared_lambda_layer

        task_table = dynamodb.Table(
            self,
            'TasksTable',
            table_name='tasks',
            partition_key=dynamodb.Attribute(
                name='task_id',
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )
        task_table.add_global_secondary_index(
            index_name='user_id-created_at-index',
            partition_key=dynamodb.Attribute(
                name='user_id',
                type=dynamodb.AttributeType.STRING,
            ),
            sort_key=dynamodb.Attribute(
                name='created_at',
                type=dynamodb.AttributeType.STRING,
            ),
        )

        users_table = dynamodb.Table(
            self,
            'UsersTable',
            table_name='users',
            partition_key=dynamodb.Attribute(
                name='user_id',
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )

        user_identity_links_table = dynamodb.Table(
            self,
            'UserIdentityLinksTable',
            table_name='user-identity-links',
            partition_key=dynamodb.Attribute(
                name='provider_identity_key',
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )

        website_update_requests_table = dynamodb.Table(
            self,
            'WebsiteUpdateRequestsTable',
            table_name='website-update-requests',
            partition_key=dynamodb.Attribute(
                name='request_id',
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )

        bootstrap_function = lambda_.Function(
            self,
            'TaskUsersBootstrapFunction',
            function_name='task-users-bootstrap',
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler='handler.main',
            code=lambda_.Code.from_asset('infra/lambda_task_user_bootstrap'),
            timeout=Duration.seconds(29),
            environment={
                'USERS_TABLE_NAME': users_table.table_name,
                'USER_IDENTITY_LINKS_TABLE_NAME': user_identity_links_table.table_name,
            },
        )
        users_table.grant_read_write_data(bootstrap_function)
        user_identity_links_table.grant_read_write_data(bootstrap_function)

        bootstrap_provider = cr.Provider(
            self,
            'TaskUsersBootstrapProvider',
            on_event_handler=bootstrap_function,
        )

        bootstrap_resource = CustomResource(
            self,
            'TaskUsersBootstrapResource',
            service_token=bootstrap_provider.service_token,
            properties={
                'InitialUserId': initial_user_id.value_as_string,
                'InitialUserDisplayName': initial_user_display_name.value_as_string,
                'InitialLineUserId': initial_line_user_id.value_as_string,
            },
        )
        bootstrap_resource.node.add_dependency(users_table)
        bootstrap_resource.node.add_dependency(user_identity_links_table)

        task_api_function = lambda_.Function(
            self,
            'TaskApiFunction',
            function_name='task-api-handler',
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler='handler.main',
            code=lambda_.Code.from_asset('infra/lambda_task_api'),
            layers=[shared_lambda_layer],
            timeout=Duration.seconds(29),
            environment={
                'TASK_TABLE_NAME': task_table.table_name,
                'TASKS_USER_CREATED_AT_INDEX_NAME': 'user_id-created_at-index',
                'USERS_TABLE_NAME': users_table.table_name,
                'USER_IDENTITY_LINKS_TABLE_NAME': user_identity_links_table.table_name,
            },
        )
        task_table.grant_read_write_data(task_api_function)
        users_table.grant_read_data(task_api_function)
        user_identity_links_table.grant_read_data(task_api_function)

        finance_table = dynamodb.Table(
            self,
            'FinanceEntriesTable',
            table_name='finance-entries',
            partition_key=dynamodb.Attribute(
                name='entry_id',
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )
        finance_table.add_global_secondary_index(
            index_name='user_id-transaction_at-index',
            partition_key=dynamodb.Attribute(
                name='user_id',
                type=dynamodb.AttributeType.STRING,
            ),
            sort_key=dynamodb.Attribute(
                name='transaction_at',
                type=dynamodb.AttributeType.STRING,
            ),
        )

        finance_api_function = lambda_.Function(
            self,
            'FinanceApiFunction',
            function_name='finance-api-handler',
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler='handler.main',
            code=lambda_.Code.from_asset('infra/lambda_finance_api'),
            layers=[shared_lambda_layer],
            timeout=Duration.seconds(29),
            environment={
                'FINANCE_TABLE_NAME': finance_table.table_name,
                'FINANCE_USER_TRANSACTION_AT_INDEX_NAME': 'user_id-transaction_at-index',
                'USERS_TABLE_NAME': users_table.table_name,
                'USER_IDENTITY_LINKS_TABLE_NAME': user_identity_links_table.table_name,
            },
        )
        finance_table.grant_read_write_data(finance_api_function)
        users_table.grant_read_data(finance_api_function)
        user_identity_links_table.grant_read_data(finance_api_function)

        google_client_secret = secretsmanager.Secret.from_secret_name_v2(
            self,
            'GoogleCalendarClientSecret',
            google_client_secret_secret_name.value_as_string,
        )
        google_refresh_token = secretsmanager.Secret.from_secret_name_v2(
            self,
            'GoogleCalendarRefreshToken',
            google_refresh_token_secret_name.value_as_string,
        )
        website_github_token = secretsmanager.Secret.from_secret_name_v2(
            self,
            'WebsiteGithubToken',
            website_github_token_secret_name.value_as_string,
        )

        schedule_api_function = lambda_.Function(
            self,
            'ScheduleApiFunction',
            function_name='schedule-api-handler',
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler='handler.main',
            code=lambda_.Code.from_asset('infra/lambda_schedule_api'),
            layers=[shared_lambda_layer],
            timeout=Duration.seconds(29),
            environment={
                'USERS_TABLE_NAME': users_table.table_name,
                'USER_IDENTITY_LINKS_TABLE_NAME': user_identity_links_table.table_name,
                'GOOGLE_CLIENT_ID': google_calendar_client_id.value_as_string,
                'GOOGLE_CLIENT_SECRET_SECRET_NAME': google_client_secret.secret_name,
                'GOOGLE_REFRESH_TOKEN_SECRET_NAME': google_refresh_token.secret_name,
                'GOOGLE_CALENDAR_ID': google_calendar_id.value_as_string,
                'GOOGLE_TOKEN_URL': 'https://oauth2.googleapis.com/token',
                'GOOGLE_CALENDAR_API_BASE_URL': 'https://www.googleapis.com/calendar/v3',
                'SCHEDULE_DEFAULT_TIMEZONE': 'Asia/Tokyo',
            },
        )
        users_table.grant_read_data(schedule_api_function)
        user_identity_links_table.grant_read_data(schedule_api_function)
        google_client_secret.grant_read(schedule_api_function)
        google_refresh_token.grant_read(schedule_api_function)

        website_api_function = lambda_.Function(
            self,
            'WebsiteApiFunction',
            function_name='website-api-handler',
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler='handler.main',
            code=lambda_.Code.from_asset('infra/lambda_website_api'),
            layers=[shared_lambda_layer],
            timeout=Duration.seconds(29),
            environment={
                'USERS_TABLE_NAME': users_table.table_name,
                'USER_IDENTITY_LINKS_TABLE_NAME': user_identity_links_table.table_name,
                'WEBSITE_UPDATE_REQUESTS_TABLE_NAME': website_update_requests_table.table_name,
                'WEBSITE_ADMIN_USER_ID': self.initial_user_id,
                'WEBSITE_GITHUB_REPO_OWNER': website_github_repo_owner.value_as_string,
                'WEBSITE_GITHUB_REPO_NAME': website_github_repo_name.value_as_string,
                'WEBSITE_GITHUB_REPO_BRANCH': website_github_repo_branch.value_as_string,
                'WEBSITE_GITHUB_CONTENT_PATH': website_github_content_path.value_as_string,
                'WEBSITE_GITHUB_DEPLOY_WORKFLOW': website_github_deploy_workflow.value_as_string,
                'WEBSITE_GITHUB_TOKEN_SECRET_NAME': website_github_token.secret_name,
                'WEBSITE_GITHUB_API_BASE_URL': 'https://api.github.com',
            },
        )
        users_table.grant_read_data(website_api_function)
        user_identity_links_table.grant_read_data(website_api_function)
        website_update_requests_table.grant_read_write_data(website_api_function)
        website_github_token.grant_read(website_api_function)

        api = apigateway.RestApi(
            self,
            'TaskManagementApi',
            rest_api_name='task-management-api',
            description='REST API for task management used by Strands AgentSkills.',
            deploy_options=apigateway.StageOptions(stage_name='prod'),
            default_cors_preflight_options=apigateway.CorsOptions(
                allow_origins=apigateway.Cors.ALL_ORIGINS,
                allow_methods=['GET', 'POST', 'PUT', 'DELETE', 'OPTIONS'],
                allow_headers=['Content-Type', 'X-Provider-Type', 'X-Provider-User-Id'],
            ),
        )

        tasks_resource = api.root.add_resource('tasks')
        task_resource = tasks_resource.add_resource('{taskId}')
        task_integration = apigateway.LambdaIntegration(task_api_function)

        tasks_resource.add_method('POST', task_integration)
        tasks_resource.add_method('GET', task_integration)
        task_resource.add_method('GET', task_integration)
        task_resource.add_method('PUT', task_integration)
        task_resource.add_method('DELETE', task_integration)

        finance_entries_resource = api.root.add_resource('finance-entries')
        finance_entry_resource = finance_entries_resource.add_resource('{entryId}')
        finance_integration = apigateway.LambdaIntegration(finance_api_function)

        finance_entries_resource.add_method('POST', finance_integration)
        finance_entries_resource.add_method('GET', finance_integration)
        finance_entry_resource.add_method('GET', finance_integration)
        finance_entry_resource.add_method('PUT', finance_integration)
        finance_entry_resource.add_method('DELETE', finance_integration)

        schedule_events_resource = api.root.add_resource('schedule-events')
        schedule_event_resource = schedule_events_resource.add_resource('{eventId}')
        schedule_integration = apigateway.LambdaIntegration(schedule_api_function)

        schedule_events_resource.add_method('POST', schedule_integration)
        schedule_events_resource.add_method('GET', schedule_integration)
        schedule_event_resource.add_method('GET', schedule_integration)
        schedule_event_resource.add_method('PUT', schedule_integration)
        schedule_event_resource.add_method('DELETE', schedule_integration)

        website_updates_resource = api.root.add_resource('website-updates')
        website_update_resource = website_updates_resource.add_resource('{requestId}')
        website_approve_resource = website_update_resource.add_resource('approve')
        website_reject_resource = website_update_resource.add_resource('reject')
        website_integration = apigateway.LambdaIntegration(website_api_function)

        website_updates_resource.add_method('POST', website_integration)
        website_updates_resource.add_method('GET', website_integration)
        website_update_resource.add_method('GET', website_integration)
        website_approve_resource.add_method('POST', website_integration)
        website_reject_resource.add_method('POST', website_integration)

        self.task_api_base_url = f'{api.url}tasks'
        self.finance_api_base_url = f'{api.url}finance-entries'
        self.schedule_api_base_url = f'{api.url}schedule-events'
        self.website_api_base_url = f'{api.url}website-updates'
        self.task_table = task_table
        self.finance_table = finance_table
        self.users_table = users_table
        self.user_identity_links_table = user_identity_links_table
        self.google_client_secret = google_client_secret
        self.google_refresh_token = google_refresh_token
        self.website_update_requests_table = website_update_requests_table

        CfnOutput(
            self,
            'TaskManagementApiBaseUrl',
            value=self.task_api_base_url,
            description='Base URL for the task management API.',
        )
        CfnOutput(
            self,
            'TaskManagementTableName',
            value=task_table.table_name,
            description='DynamoDB table name for task management.',
        )
        CfnOutput(
            self,
            'FinanceEntriesTableName',
            value=finance_table.table_name,
            description='DynamoDB table name for finance entries.',
        )
        CfnOutput(
            self,
            'FinanceEntriesApiBaseUrl',
            value=self.finance_api_base_url,
            description='Base URL for the finance entries API.',
        )
        CfnOutput(
            self,
            'ScheduleEventsApiBaseUrl',
            value=self.schedule_api_base_url,
            description='Base URL for the schedule events API.',
        )
        CfnOutput(
            self,
            'WebsiteUpdatesApiBaseUrl',
            value=self.website_api_base_url,
            description='Base URL for the website update API.',
        )
        CfnOutput(
            self,
            'WebsiteUpdateRequestsTableName',
            value=website_update_requests_table.table_name,
            description='DynamoDB table name for website update requests.',
        )
        CfnOutput(
            self,
            'UsersTableName',
            value=users_table.table_name,
            description='DynamoDB table name for users.',
        )
        CfnOutput(
            self,
            'UserIdentityLinksTableName',
            value=user_identity_links_table.table_name,
            description='DynamoDB table name for user identity links.',
        )
