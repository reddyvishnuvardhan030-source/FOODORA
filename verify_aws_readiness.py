"""Non-destructive AWS IAM, DynamoDB (8 tables), and SNS pre-flight readiness check."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Mapping

import boto3
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.aws.clients import create_dynamodb_client, create_sns_client
from app.aws.dynamodb_setup import build_table_definitions
from app.config import Config


def inspect_aws_readiness(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Check IAM identity, DynamoDB table readiness, and SNS topic accessibility without mutating AWS."""
    cfg = config or {
        "AWS_REGION": Config.AWS_REGION,
        "DYNAMODB_ENDPOINT_URL": Config.DYNAMODB_ENDPOINT_URL,
        "STORAGE_BACKEND": Config.STORAGE_BACKEND,
        "USERS_TABLE": Config.USERS_TABLE,
        "RESTAURANTS_TABLE": Config.RESTAURANTS_TABLE,
        "FOOD_ITEMS_TABLE": Config.FOOD_ITEMS_TABLE,
        "ORDERS_TABLE": Config.ORDERS_TABLE,
        "PAYMENTS_TABLE": Config.PAYMENTS_TABLE,
        "COUPONS_TABLE": Config.COUPONS_TABLE,
        "AUDIT_LOGS_TABLE": Config.AUDIT_LOGS_TABLE,
        "SETTINGS_TABLE": Config.SETTINGS_TABLE,
        "SNS_ENABLED": Config.SNS_ENABLED,
        "SNS_TOPIC_ARN": Config.SNS_TOPIC_ARN,
    }
    report: dict[str, Any] = {
        "storage_backend": cfg.get("STORAGE_BACKEND", "local"),
        "region": cfg.get("AWS_REGION", "us-east-1"),
        "credentials": {"status": "unchecked"},
        "dynamodb_tables": {},
        "sns_topic": {"enabled": bool(cfg.get("SNS_ENABLED", False)), "status": "disabled"},
    }

    try:
        sts = boto3.client("sts", region_name=str(cfg.get("AWS_REGION", "us-east-1")))
        ident = sts.get_caller_identity()
        report["credentials"] = {
            "status": "authorized",
            "account": ident.get("Account", ""),
            "arn": ident.get("Arn", ""),
        }
    except (NoCredentialsError, ClientError, BotoCoreError) as exc:
        report["credentials"] = {
            "status": "not_configured",
            "detail": str(exc),
        }
        return report

    ddb = create_dynamodb_client(cfg)
    for table_def in build_table_definitions(cfg):
        tname = table_def["TableName"]
        try:
            desc = ddb.describe_table(TableName=tname)
            report["dynamodb_tables"][tname] = {
                "status": desc["Table"].get("TableStatus", "UNKNOWN"),
                "item_count": desc["Table"].get("ItemCount", 0),
            }
        except (ClientError, BotoCoreError) as exc:
            report["dynamodb_tables"][tname] = {"status": "error", "detail": str(exc)}

    if cfg.get("SNS_ENABLED"):
        topic_arn = str(cfg.get("SNS_TOPIC_ARN", "")).strip()
        if not topic_arn:
            report["sns_topic"] = {"enabled": True, "status": "misconfigured", "detail": "SNS_TOPIC_ARN is empty."}
        else:
            try:
                sns = create_sns_client(cfg)
                attrs = sns.get_topic_attributes(TopicArn=topic_arn).get("Attributes", {})
                report["sns_topic"] = {
                    "enabled": True,
                    "status": "ready",
                    "topic_arn": topic_arn,
                    "subscriptions_confirmed": int(attrs.get("SubscriptionsConfirmed", 0)),
                }
            except (ClientError, BotoCoreError) as exc:
                report["sns_topic"] = {"enabled": True, "status": "error", "detail": str(exc)}

    return report


def main() -> int:
    result = inspect_aws_readiness()
    print(json.dumps(result, indent=2))
    return 0 if result["credentials"].get("status") == "authorized" else 1


if __name__ == "__main__":
    raise SystemExit(main())
