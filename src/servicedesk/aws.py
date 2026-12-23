"""boto3 clients, created once per Lambda container and reused between invocations."""

import os
from functools import cache

import boto3
from botocore.config import Config


@cache
def client(name):
    options = {"retries": {"mode": "standard", "max_attempts": 3}, "connect_timeout": 2, "read_timeout": 5}
    if name == "s3":
        # Presigned URLs must point at the regional endpoint, otherwise S3 answers new buckets with a redirect.
        region = os.environ["AWS_REGION"]
        options.update(signature_version="s3v4", s3={"addressing_style": "virtual"})
        return boto3.client(
            "s3", region_name=region, endpoint_url=f"https://s3.{region}.amazonaws.com", config=Config(**options)
        )
    return boto3.client(name, config=Config(**options))


@cache
def table():
    return boto3.resource("dynamodb", config=Config(retries={"mode": "standard", "max_attempts": 3})).Table(
        os.environ["TABLE_NAME"]
    )
