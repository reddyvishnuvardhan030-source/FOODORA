"""Idempotent migration tool copying existing local SQLite records into Amazon DynamoDB."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping

from boto3.dynamodb.conditions import Attr
from botocore.exceptions import BotoCoreError, ClientError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.aws.clients import create_dynamodb_resource
from app.config import Config
from app.repositories.base import utc_now_iso
from app.repositories.dynamodb_repo import _to_dynamodb
from app.repositories.local_sqlite import create_sqlite_repositories


def migrate_sqlite_to_dynamodb(
    sqlite_path: str,
    config: Mapping[str, Any],
    *,
    resource: Any | None = None,
    dry_run: bool = False,
    overwrite: bool = False,
) -> dict[str, dict[str, int]]:
    """Copy existing SQLite records into all 8 DynamoDB tables without modifying SQLite."""
    local = create_sqlite_repositories(sqlite_path)
    ddb = resource if resource is not None else create_dynamodb_resource(config)

    settings_rows: list[dict[str, Any]] = []
    for key in ("pricing", "categories", "initial_seed", "south_indian_seed_v1"):
        val = local.settings.get_setting(key)
        if val is not None:
            settings_rows.append(
                {
                    "setting_key": key,
                    "value": val,
                    "updated_at": val.get("updated_at") or utc_now_iso(),
                }
            )

    datasets: list[tuple[str, str, list[dict[str, Any]]]] = [
        (str(config.get("USERS_TABLE", "Users")), "user_id", local.users.list_users()),
        (
            str(config.get("RESTAURANTS_TABLE", "Restaurants")),
            "restaurant_id",
            local.restaurants.list_restaurants(),
        ),
        (str(config.get("FOOD_ITEMS_TABLE", "FoodItems")), "item_id", local.food_items.list_food_items()),
        (str(config.get("ORDERS_TABLE", "Orders")), "order_id", local.orders.list_all_orders()),
        (str(config.get("PAYMENTS_TABLE", "Payments")), "payment_id", local.payments.list_all_payments()),
        (str(config.get("COUPONS_TABLE", "Coupons")), "code", local.coupons.list_coupons()),
        (
            str(config.get("AUDIT_LOGS_TABLE", "AuditLogs")),
            "log_id",
            local.audit_logs.list_audit_logs(limit=10000),
        ),
        (str(config.get("SETTINGS_TABLE", "PlatformSettings")), "setting_key", settings_rows),
    ]

    summary: dict[str, dict[str, int]] = {}
    for table_name, pk_field, rows in datasets:
        table = ddb.Table(table_name) if not dry_run else None
        migrated = 0
        skipped = 0
        for row in rows:
            if dry_run:
                migrated += 1
                continue
            kwargs: dict[str, Any] = {"Item": _to_dynamodb(row)}
            if not overwrite:
                kwargs["ConditionExpression"] = Attr(pk_field).not_exists()
            try:
                table.put_item(**kwargs)
                migrated += 1
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                    skipped += 1
                else:
                    raise
        summary[table_name] = {"source_rows": len(rows), "migrated": migrated, "skipped": skipped}
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate Savorya SQLite data to Amazon DynamoDB.")
    parser.add_argument("--sqlite-path", default=Config.LOCAL_DB_PATH)
    parser.add_argument("--dry-run", action="store_true", help="Count rows without writing to AWS.")
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing DynamoDB items matching the primary key.",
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
    try:
        summary = migrate_sqlite_to_dynamodb(
            args.sqlite_path, cfg, dry_run=args.dry_run, overwrite=args.overwrite
        )
    except (ClientError, BotoCoreError) as exc:
        print(f"DynamoDB migration failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps({"dry_run": args.dry_run, "tables": summary}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
