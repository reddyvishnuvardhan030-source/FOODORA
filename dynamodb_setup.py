"""Idempotent Amazon DynamoDB table and GSI provisioning helper."""

from __future__ import annotations

from typing import Any, Mapping

from botocore.exceptions import ClientError


def build_table_definitions(config: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return DynamoDB schema definitions for all platform tables and GSIs."""
    users_table = str(config.get("USERS_TABLE", "Users"))
    restaurants_table = str(config.get("RESTAURANTS_TABLE", "Restaurants"))
    food_items_table = str(config.get("FOOD_ITEMS_TABLE", "FoodItems"))
    orders_table = str(config.get("ORDERS_TABLE", "Orders"))
    payments_table = str(config.get("PAYMENTS_TABLE", "Payments"))
    coupons_table = str(config.get("COUPONS_TABLE", "Coupons"))
    audit_logs_table = str(config.get("AUDIT_LOGS_TABLE", "AuditLogs"))
    settings_table = str(config.get("SETTINGS_TABLE", "PlatformSettings"))

    return [
        {
            "TableName": users_table,
            "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": "user_id", "KeyType": "HASH"}],
            "AttributeDefinitions": [
                {"AttributeName": "user_id", "AttributeType": "S"},
                {"AttributeName": "email", "AttributeType": "S"},
            ],
            "GlobalSecondaryIndexes": [
                {
                    "IndexName": "email-index",
                    "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        },
        {
            "TableName": restaurants_table,
            "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": "restaurant_id", "KeyType": "HASH"}],
            "AttributeDefinitions": [
                {"AttributeName": "restaurant_id", "AttributeType": "S"},
            ],
        },
        {
            "TableName": food_items_table,
            "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": "item_id", "KeyType": "HASH"}],
            "AttributeDefinitions": [
                {"AttributeName": "item_id", "AttributeType": "S"},
                {"AttributeName": "restaurant_id", "AttributeType": "S"},
                {"AttributeName": "category", "AttributeType": "S"},
            ],
            "GlobalSecondaryIndexes": [
                {
                    "IndexName": "restaurant-index",
                    "KeySchema": [
                        {"AttributeName": "restaurant_id", "KeyType": "HASH"},
                        {"AttributeName": "category", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
                {
                    "IndexName": "category-index",
                    "KeySchema": [
                        {"AttributeName": "category", "KeyType": "HASH"},
                        {"AttributeName": "item_id", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
            ],
        },
        {
            "TableName": orders_table,
            "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": "order_id", "KeyType": "HASH"}],
            "AttributeDefinitions": [
                {"AttributeName": "order_id", "AttributeType": "S"},
                {"AttributeName": "user_id", "AttributeType": "S"},
                {"AttributeName": "status", "AttributeType": "S"},
                {"AttributeName": "created_at", "AttributeType": "S"},
            ],
            "GlobalSecondaryIndexes": [
                {
                    "IndexName": "user-orders-index",
                    "KeySchema": [
                        {"AttributeName": "user_id", "KeyType": "HASH"},
                        {"AttributeName": "created_at", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
                {
                    "IndexName": "status-orders-index",
                    "KeySchema": [
                        {"AttributeName": "status", "KeyType": "HASH"},
                        {"AttributeName": "created_at", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
            ],
        },
        {
            "TableName": payments_table,
            "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": "payment_id", "KeyType": "HASH"}],
            "AttributeDefinitions": [
                {"AttributeName": "payment_id", "AttributeType": "S"},
                {"AttributeName": "order_id", "AttributeType": "S"},
                {"AttributeName": "user_id", "AttributeType": "S"},
                {"AttributeName": "status", "AttributeType": "S"},
                {"AttributeName": "created_at", "AttributeType": "S"},
            ],
            "GlobalSecondaryIndexes": [
                {
                    "IndexName": "order-payments-index",
                    "KeySchema": [{"AttributeName": "order_id", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                },
                {
                    "IndexName": "user-payments-index",
                    "KeySchema": [
                        {"AttributeName": "user_id", "KeyType": "HASH"},
                        {"AttributeName": "created_at", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
                {
                    "IndexName": "status-payments-index",
                    "KeySchema": [
                        {"AttributeName": "status", "KeyType": "HASH"},
                        {"AttributeName": "created_at", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
            ],
        },
        {
            "TableName": coupons_table,
            "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": "code", "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": "code", "AttributeType": "S"}],
        },
        {
            "TableName": audit_logs_table,
            "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": "log_id", "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": "log_id", "AttributeType": "S"}],
        },
        {
            "TableName": settings_table,
            "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": "setting_key", "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": "setting_key", "AttributeType": "S"}],
        },
    ]


def ensure_dynamodb_tables(
    client: Any,
    config: Mapping[str, Any],
    *,
    wait_for_active: bool = True,
) -> dict[str, list[str]]:
    """Create missing DynamoDB tables and optionally wait until each becomes ACTIVE."""
    definitions = build_table_definitions(config)
    existing_names: set[str] = set()

    paginator = client.get_paginator("list_tables")
    for page in paginator.paginate():
        existing_names.update(page.get("TableNames", []))

    created: list[str] = []
    skipped: list[str] = []

    for table_def in definitions:
        name = table_def["TableName"]
        if name in existing_names:
            skipped.append(name)
            continue
        try:
            client.create_table(**table_def)
            created.append(name)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ResourceInUseException":
                skipped.append(name)
            else:
                raise

    if wait_for_active and created:
        waiter = client.get_waiter("table_exists")
        for name in created:
            waiter.wait(TableName=name)

    return {"created": created, "skipped": skipped}
