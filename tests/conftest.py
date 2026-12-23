import json
import os

import boto3
import pytest
from moto import mock_aws

ACCOUNT = "123456789012"
REGION = "eu-central-1"


@pytest.fixture(autouse=True)
def aws(monkeypatch):
    """A fresh fake AWS account for every test. The fake keys make sure a test can never reach a real one."""
    for name, value in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_REGION": REGION,
        "AWS_DEFAULT_REGION": REGION,
        "TABLE_NAME": "desk",
        "FILES_BUCKET": "desk-files",
        "TOPIC_ARN": f"arn:aws:sns:{REGION}:{ACCOUNT}:desk",
        "SCHEDULE_GROUP": "desk",
        "SLA_DUE_ARN": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:sla-due",
        "SCHEDULER_ROLE_ARN": f"arn:aws:iam::{ACCOUNT}:role/scheduler",
        "DLQ_ARN": f"arn:aws:sqs:{REGION}:{ACCOUNT}:dlq",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        from servicedesk import aws as clients

        clients.client.cache_clear()
        clients.table.cache_clear()
        create_backend()
        yield
        clients.client.cache_clear()
        clients.table.cache_clear()


def create_backend():
    text = [{"AttributeName": n, "AttributeType": "S"} for n in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")]

    def keys(prefix):
        return [
            {"AttributeName": f"{prefix}PK", "KeyType": "HASH"},
            {"AttributeName": f"{prefix}SK", "KeyType": "RANGE"},
        ]

    boto3.client("dynamodb").create_table(
        TableName=os.environ["TABLE_NAME"],
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=text,
        KeySchema=keys(""),
        GlobalSecondaryIndexes=[
            {"IndexName": n, "KeySchema": keys(n), "Projection": {"ProjectionType": "ALL"}} for n in ("GSI1", "GSI2")
        ],
    )
    boto3.client("s3").create_bucket(
        Bucket=os.environ["FILES_BUCKET"], CreateBucketConfiguration={"LocationConstraint": REGION}
    )
    boto3.client("sns").create_topic(Name="desk")
    boto3.client("scheduler").create_schedule_group(Name="desk")


class Context:
    aws_request_id = "req-1"


@pytest.fixture
def call():
    """Call the API the way API Gateway does: call("sara", "POST /api/tickets", {...})."""
    from servicedesk import api

    groups = {"sara": "", "omar": "[agent]", "mona": "[agent manager]", "nour": ""}

    def _call(user, route, body=None, query=None, **path):
        answer = api.handler(
            {
                "routeKey": route,
                "pathParameters": path,
                "queryStringParameters": query,
                "body": body if isinstance(body, str) else json.dumps(body) if body is not None else None,
                "requestContext": {
                    "authorizer": {"jwt": {"claims": {"username": user, "cognito:groups": groups[user]}}}
                },
            },
            Context(),
        )
        return answer["statusCode"], json.loads(answer["body"])

    return _call


@pytest.fixture
def ticket(call):
    def _ticket(user="sara", **fields):
        status, body = call(
            user, "POST /api/tickets", {"title": "VPN drops", "description": "Every ten minutes", **fields}
        )
        assert status == 201, body
        return body

    return _ticket


def outbox():
    """What the EventBridge Pipe would publish: every EVENT item, oldest first."""
    items = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"]).scan()["Items"]
    return sorted((i for i in items if i["SK"].startswith("EVENT#")), key=lambda i: i["SK"])
