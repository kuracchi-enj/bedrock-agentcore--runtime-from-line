#!/usr/bin/env python3
import aws_cdk as cdk

from src.line_webhook_receiver_stack import LineWebhookReceiverStack


app = cdk.App()

LineWebhookReceiverStack(
    app,
    "LineWebhookReceiverStack",
)

app.synth()
