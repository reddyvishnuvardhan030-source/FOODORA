"""Lazy AWS Boto3 client and resource factories using IAM roles / standard credential chain."""

from __future__ import annotations

from typing import Any, Mapping

import boto3
from botocore.config import Config as BotoConfig

_DEFAULT_BOTO_CONFIG = BotoConfig(
    connect_timeout=5,
    read_timeout=10,
    retries={"max_attempts": 3, "mode": "standard"},
)


def create_dynamodb_resource(config: Mapping[str, Any]) -> Any:
    """Create a boto3 DynamoDB resource without hardcoded credentials."""
    kwargs: dict[str, Any] = {
        "region_name": str(config.get("AWS_REGION", "us-east-1")),
        "config": _DEFAULT_BOTO_CONFIG,
    }
    endpoint_url = config.get("DYNAMODB_ENDPOINT_URL")
    if endpoint_url:
        kwargs["endpoint_url"] = str(endpoint_url)
    return boto3.resource("dynamodb", **kwargs)


def create_dynamodb_client(config: Mapping[str, Any]) -> Any:
    """Create a low-level boto3 DynamoDB client."""
    kwargs: dict[str, Any] = {
        "region_name": str(config.get("AWS_REGION", "us-east-1")),
        "config": _DEFAULT_BOTO_CONFIG,
    }
    endpoint_url = config.get("DYNAMODB_ENDPOINT_URL")
    if endpoint_url:
        kwargs["endpoint_url"] = str(endpoint_url)
    return boto3.client("dynamodb", **kwargs)


def create_sns_client(config: Mapping[str, Any]) -> Any:
    """Create a boto3 SNS client using the host IAM role or standard AWS credential chain."""
    return boto3.client(
        "sns",
        region_name=str(config.get("AWS_REGION", "us-east-1")),
        config=_DEFAULT_BOTO_CONFIG,
    )
