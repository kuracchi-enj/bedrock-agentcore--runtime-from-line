from aws_cdk import CfnOutput, CfnParameter, CustomResource, Duration, Stack
from aws_cdk import aws_apigateway as apigateway
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_lambda as lambda_
from aws_cdk import custom_resources as cr
from constructs import Construct


class TaskManagementStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        initial_user_id = CfnParameter(
            self,
            "InitialUserId",
            type="String",
            description="Internal user ID for the initial seeded user.",
        )
        initial_user_display_name = CfnParameter(
            self,
            "InitialUserDisplayName",
            type="String",
            description="Display name for the initial seeded user.",
        )
        initial_line_user_id = CfnParameter(
            self,
            "InitialLineUserId",
            type="String",
            description="LINE userId to link to the initial seeded user.",
        )

        task_table = dynamodb.Table(
            self,
            "TasksTable",
            table_name="tasks",
            partition_key=dynamodb.Attribute(
                name="task_id",
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )
        task_table.add_global_secondary_index(
            index_name="user_id-created_at-index",
            partition_key=dynamodb.Attribute(
                name="user_id",
                type=dynamodb.AttributeType.STRING,
            ),
            sort_key=dynamodb.Attribute(
                name="created_at",
                type=dynamodb.AttributeType.STRING,
            ),
        )

        users_table = dynamodb.Table(
            self,
            "UsersTable",
            table_name="users",
            partition_key=dynamodb.Attribute(
                name="user_id",
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )

        user_identity_links_table = dynamodb.Table(
            self,
            "UserIdentityLinksTable",
            table_name="user-identity-links",
            partition_key=dynamodb.Attribute(
                name="provider_identity_key",
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )

        bootstrap_function = lambda_.Function(
            self,
            "TaskUsersBootstrapFunction",
            function_name="task-users-bootstrap",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.main",
            code=lambda_.Code.from_asset("infra/lambda_task_user_bootstrap"),
            timeout=Duration.seconds(29),
            environment={
                "USERS_TABLE_NAME": users_table.table_name,
                "USER_IDENTITY_LINKS_TABLE_NAME": user_identity_links_table.table_name,
            },
        )
        users_table.grant_read_write_data(bootstrap_function)
        user_identity_links_table.grant_read_write_data(bootstrap_function)

        bootstrap_provider = cr.Provider(
            self,
            "TaskUsersBootstrapProvider",
            on_event_handler=bootstrap_function,
        )

        bootstrap_resource = CustomResource(
            self,
            "TaskUsersBootstrapResource",
            service_token=bootstrap_provider.service_token,
            properties={
                "InitialUserId": initial_user_id.value_as_string,
                "InitialUserDisplayName": initial_user_display_name.value_as_string,
                "InitialLineUserId": initial_line_user_id.value_as_string,
            },
        )
        bootstrap_resource.node.add_dependency(users_table)
        bootstrap_resource.node.add_dependency(user_identity_links_table)

        task_api_function = lambda_.Function(
            self,
            "TaskApiFunction",
            function_name="task-api-handler",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.main",
            code=lambda_.Code.from_asset("infra/lambda_task_api"),
            timeout=Duration.seconds(29),
            environment={
                "TASK_TABLE_NAME": task_table.table_name,
                "TASKS_USER_CREATED_AT_INDEX_NAME": "user_id-created_at-index",
                "USERS_TABLE_NAME": users_table.table_name,
                "USER_IDENTITY_LINKS_TABLE_NAME": user_identity_links_table.table_name,
            },
        )
        task_table.grant_read_write_data(task_api_function)
        users_table.grant_read_data(task_api_function)
        user_identity_links_table.grant_read_data(task_api_function)

        finance_table = dynamodb.Table(
            self,
            "FinanceEntriesTable",
            table_name="finance-entries",
            partition_key=dynamodb.Attribute(
                name="entry_id",
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
        )
        finance_table.add_global_secondary_index(
            index_name="user_id-transaction_at-index",
            partition_key=dynamodb.Attribute(
                name="user_id",
                type=dynamodb.AttributeType.STRING,
            ),
            sort_key=dynamodb.Attribute(
                name="transaction_at",
                type=dynamodb.AttributeType.STRING,
            ),
        )

        finance_api_function = lambda_.Function(
            self,
            "FinanceApiFunction",
            function_name="finance-api-handler",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.main",
            code=lambda_.Code.from_asset("infra/lambda_finance_api"),
            timeout=Duration.seconds(29),
            environment={
                "FINANCE_TABLE_NAME": finance_table.table_name,
                "FINANCE_USER_TRANSACTION_AT_INDEX_NAME": "user_id-transaction_at-index",
                "USERS_TABLE_NAME": users_table.table_name,
                "USER_IDENTITY_LINKS_TABLE_NAME": user_identity_links_table.table_name,
            },
        )
        finance_table.grant_read_write_data(finance_api_function)
        users_table.grant_read_data(finance_api_function)
        user_identity_links_table.grant_read_data(finance_api_function)

        api = apigateway.RestApi(
            self,
            "TaskManagementApi",
            rest_api_name="task-management-api",
            description="REST API for task management used by Strands AgentSkills.",
            deploy_options=apigateway.StageOptions(stage_name="prod"),
            default_cors_preflight_options=apigateway.CorsOptions(
                allow_origins=apigateway.Cors.ALL_ORIGINS,
                allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
                allow_headers=["Content-Type", "X-Provider-Type", "X-Provider-User-Id"],
            ),
        )

        tasks_resource = api.root.add_resource("tasks")
        task_resource = tasks_resource.add_resource("{taskId}")
        task_integration = apigateway.LambdaIntegration(task_api_function)

        tasks_resource.add_method("POST", task_integration)
        tasks_resource.add_method("GET", task_integration)
        task_resource.add_method("GET", task_integration)
        task_resource.add_method("PUT", task_integration)
        task_resource.add_method("DELETE", task_integration)

        finance_entries_resource = api.root.add_resource("finance-entries")
        finance_entry_resource = finance_entries_resource.add_resource("{entryId}")
        finance_integration = apigateway.LambdaIntegration(finance_api_function)

        finance_entries_resource.add_method("POST", finance_integration)
        finance_entries_resource.add_method("GET", finance_integration)
        finance_entry_resource.add_method("GET", finance_integration)
        finance_entry_resource.add_method("PUT", finance_integration)
        finance_entry_resource.add_method("DELETE", finance_integration)

        self.task_api_base_url = f"{api.url}tasks"
        self.finance_api_base_url = f"{api.url}finance-entries"

        CfnOutput(
            self,
            "TaskManagementApiBaseUrl",
            value=self.task_api_base_url,
            description="Base URL for the task management API.",
        )
        CfnOutput(
            self,
            "TaskManagementTableName",
            value=task_table.table_name,
            description="DynamoDB table name for task management.",
        )
        CfnOutput(
            self,
            "FinanceEntriesTableName",
            value=finance_table.table_name,
            description="DynamoDB table name for finance entries.",
        )
        CfnOutput(
            self,
            "FinanceEntriesApiBaseUrl",
            value=self.finance_api_base_url,
            description="Base URL for the finance entries API.",
        )
        CfnOutput(
            self,
            "UsersTableName",
            value=users_table.table_name,
            description="DynamoDB table name for users.",
        )
        CfnOutput(
            self,
            "UserIdentityLinksTableName",
            value=user_identity_links_table.table_name,
            description="DynamoDB table name for user identity links.",
        )
