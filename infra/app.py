#!/usr/bin/env python3
import aws_cdk as cdk

from src.dashboard_stack import DashboardStack
from src.line_webhook_receiver_stack import LineWebhookReceiverStack
from src.task_management_stack import TaskManagementStack


app = cdk.App()

task_management_stack = TaskManagementStack(
    app,
    'TaskManagementStack',
)

LineWebhookReceiverStack(
    app,
    'LineWebhookReceiverStack',
    task_api_base_url=task_management_stack.task_api_base_url,
    finance_api_base_url=task_management_stack.finance_api_base_url,
    schedule_api_base_url=task_management_stack.schedule_api_base_url,
    website_api_base_url=task_management_stack.website_api_base_url,
)

DashboardStack(
    app,
    'DashboardStack',
    task_management_stack=task_management_stack,
)

app.synth()
