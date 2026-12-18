"""CLI script to provision Amazon DynamoDB tables and GSIs for Savorya."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.aws.clients import create_dynamodb_client
from app.aws.dynamodb_setup import build_table_definitions, ensure_dynamodb_tables
from app.config import Config


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or inspect Savorya DynamoDB tables.")
    parser.add_argument(
        "--print-schema",
        action="store_true",
        help="Print all DynamoDB table definitions and GSIs as JSON without calling AWS.",
    )
    args = parser.parse_args()

    cfg = {
        "AWS_REGION": Config.AWS_REGION,
        "DYNAMODB_ENDPOINT_URL": Config.DYNAMODB_ENDPOINT_URL,
        "USERS_TABLE": Config.USERS_TABLE,
        "RESTAURANTS_TABLE": Config.RESTAURANTS_TABLE,
        "FOOD_ITEMS_TABLE": Config.FOOD_ITEMS_TABLE,
        "ORDERS_TABLE": Config.ORDERS_TABLE,
        "PAYMENTS_TABLE": Config.PAYMENTS_TABLE,
        "COUPONS_TABLE": Config.COUPONS_TABLE,
        "AUDIT_LOGS_TABLE": Config.AUDIT_LOGS_TABLE,
        "SETTINGS_TABLE": Config.SETTINGS_TABLE,
    }
    if args.print_schema:
        print(json.dumps(build_table_definitions(cfg), indent=2))
        return 0

    print(f"Checking/creating DynamoDB tables in region '{cfg['AWS_REGION']}'...")
    try:
        client = create_dynamodb_client(cfg)
        result = ensure_dynamodb_tables(client, cfg, wait_for_active=True)
    except (NoCredentialsError, ClientError, BotoCoreError) as exc:
        print(f"AWS DynamoDB error: {exc}", file=sys.stderr)
        return 1

    print(f"Created tables: {result['created'] or 'None'}")
    print(f"Existing (skipped) tables: {result['skipped'] or 'None'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
