"""Phase 6 tests: DynamoDB repositories, table provisioning, SNS notifications & error handling."""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber
from werkzeug.security import generate_password_hash

from app import create_app
from app.aws.dynamodb_setup import build_table_definitions, ensure_dynamodb_tables
from app.aws.sns_notifier import SNSNotifier
from app.config import TestingConfig
from app.repositories.base import DuplicateEmailError, RepositoryError
from app.repositories.dynamodb_repo import create_dynamodb_repositories
from app.services.order_service import PAYMENT_METHODS


def _assert_no_raw_floats(obj: Any) -> None:
    """Enforce DynamoDB's rule rejecting Python float values."""
    if isinstance(obj, float):
        raise TypeError("Float types are not supported by DynamoDB. Use Decimal types instead.")
    if isinstance(obj, dict):
        for v in obj.values():
            _assert_no_raw_floats(v)
    elif isinstance(obj, list):
        for v in obj:
            _assert_no_raw_floats(v)


class _FakeBatchWriter:
    def __init__(self, table: _FakeDynamoTable) -> None:
        self._table = table

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def delete_item(self, Key: dict[str, Any]) -> None:
        self._table.delete_item(Key=Key)


class _FakeDynamoTable:
    """In-memory DynamoDB Table simulator enforcing Decimal types, conditions, and pagination."""

    def __init__(self, key_field: str, page_size: int = 50) -> None:
        self.key_field = key_field
        self.page_size = page_size
        self.rows: dict[str, dict[str, Any]] = {}
        self.last_update_names: dict[str, str] = {}

    def put_item(self, Item: dict[str, Any], ConditionExpression: Any = None) -> dict[str, Any]:
        _assert_no_raw_floats(Item)
        pk = Item[self.key_field]
        if ConditionExpression is not None and pk in self.rows:
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Exists"}},
                "PutItem",
            )
        self.rows[pk] = deepcopy(Item)
        return {}

    def get_item(self, Key: dict[str, Any]) -> dict[str, Any]:
        pk = Key[self.key_field]
        item = self.rows.get(pk)
        return {"Item": deepcopy(item)} if item is not None else {}

    def scan(self, ExclusiveStartKey: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        all_items = [deepcopy(v) for v in self.rows.values()]
        start = int(ExclusiveStartKey["offset"]) if ExclusiveStartKey else 0
        chunk = all_items[start : start + self.page_size]
        resp: dict[str, Any] = {"Items": chunk}
        if start + self.page_size < len(all_items):
            resp["LastEvaluatedKey"] = {"offset": start + self.page_size}
        return resp

    def query(
        self,
        IndexName: str | None = None,
        KeyConditionExpression: Any = None,
        ExclusiveStartKey: dict[str, Any] | None = None,
        Limit: int | None = None,
        ScanIndexForward: bool = True,
        **kwargs: Any,
    ) -> dict[str, Any]:
        # Extract equality key from boto3 ConditionBase expression
        expr_dict = KeyConditionExpression.get_expression()
        col_name = expr_dict["values"][0].name
        target_val = expr_dict["values"][1]

        matched = [
            deepcopy(v)
            for v in self.rows.values()
            if v.get(col_name) == target_val
        ]
        if IndexName in {"user-orders-index", "status-orders-index", "user-payments-index"}:
            matched.sort(key=lambda r: r.get("created_at", ""), reverse=not ScanIndexForward)

        start = int(ExclusiveStartKey["offset"]) if ExclusiveStartKey else 0
        cap = Limit if Limit is not None else self.page_size
        chunk = matched[start : start + cap]
        resp: dict[str, Any] = {"Items": chunk}
        if Limit is None and start + cap < len(matched):
            resp["LastEvaluatedKey"] = {"offset": start + cap}
        return resp

    def update_item(
        self,
        Key: dict[str, Any],
        UpdateExpression: str,
        ExpressionAttributeNames: dict[str, str],
        ExpressionAttributeValues: dict[str, Any],
        ConditionExpression: Any = None,
        ReturnValues: str = "NONE",
    ) -> dict[str, Any]:
        _assert_no_raw_floats(ExpressionAttributeValues)
        pk = Key[self.key_field]
        if ConditionExpression is not None and pk not in self.rows:
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Missing"}},
                "UpdateItem",
            )
        self.last_update_names = dict(ExpressionAttributeNames)
        record = self.rows[pk]
        assignments = UpdateExpression.removeprefix("SET ").split(", ")
        for clause in assignments:
            lhs, rhs = clause.split(" = ")
            field_name = ExpressionAttributeNames[lhs]
            record[field_name] = deepcopy(ExpressionAttributeValues[rhs])
        return {"Attributes": deepcopy(record)} if ReturnValues == "ALL_NEW" else {}

    def delete_item(self, Key: dict[str, Any], ConditionExpression: Any = None) -> dict[str, Any]:
        pk = Key[self.key_field]
        if ConditionExpression is not None and pk not in self.rows:
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Missing"}},
                "DeleteItem",
            )
        self.rows.pop(pk, None)
        return {}

    def batch_writer(self) -> _FakeBatchWriter:
        return _FakeBatchWriter(self)


class _FakeDynamoResource:
    def __init__(self, page_size: int = 50) -> None:
        self.tables = {
            "Users": _FakeDynamoTable("user_id", page_size=page_size),
            "Restaurants": _FakeDynamoTable("restaurant_id", page_size=page_size),
            "FoodItems": _FakeDynamoTable("item_id", page_size=page_size),
            "Orders": _FakeDynamoTable("order_id", page_size=page_size),
            "Payments": _FakeDynamoTable("payment_id", page_size=page_size),
            "Coupons": _FakeDynamoTable("code", page_size=page_size),
            "AuditLogs": _FakeDynamoTable("log_id", page_size=page_size),
            "PlatformSettings": _FakeDynamoTable("setting_key", page_size=page_size),
        }

    def Table(self, name: str) -> _FakeDynamoTable:
        return self.tables[name]


class _FakeDynamoClient:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def describe_table(self, TableName: str) -> dict[str, Any]:
        if self.fail:
            raise ClientError(
                {"Error": {"Code": "ResourceNotFoundException", "Message": "Table missing"}},
                "DescribeTable",
            )
        return {"Table": {"TableName": TableName, "TableStatus": "ACTIVE"}}


def test_dynamodb_table_definitions_and_idempotent_setup():
    cfg = {
        "AWS_REGION": "us-east-1",
        "USERS_TABLE": "Users",
        "RESTAURANTS_TABLE": "Restaurants",
        "FOOD_ITEMS_TABLE": "FoodItems",
        "ORDERS_TABLE": "Orders",
        "PAYMENTS_TABLE": "Payments",
        "COUPONS_TABLE": "Coupons",
        "AUDIT_LOGS_TABLE": "AuditLogs",
        "SETTINGS_TABLE": "PlatformSettings",
    }
    expected_tables = [
        "Users",
        "Restaurants",
        "FoodItems",
        "Orders",
        "Payments",
        "Coupons",
        "AuditLogs",
        "PlatformSettings",
    ]
    defs = build_table_definitions(cfg)
    assert [d["TableName"] for d in defs] == expected_tables

    client = boto3.client(
        "dynamodb",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    no_gsi_tables = {"Restaurants", "Coupons", "AuditLogs", "PlatformSettings"}
    with Stubber(client) as stubber:
        stubber.add_response("list_tables", {"TableNames": ["Users"]})
        for name in expected_tables[1:]:
            stubber.add_response(
                "create_table",
                {"TableDescription": {"TableName": name, "TableStatus": "ACTIVE"}},
                expected_params={
                    "TableName": name,
                    "BillingMode": "PAY_PER_REQUEST",
                    "KeySchema": ANY,
                    "AttributeDefinitions": ANY,
                    **({"GlobalSecondaryIndexes": ANY} if name not in no_gsi_tables else {}),
                },
            )
        result = ensure_dynamodb_tables(client, cfg, wait_for_active=False)

    assert result["skipped"] == ["Users"]
    assert result["created"] == expected_tables[1:]


def test_dynamodb_repositories_decimal_pagination_and_health():
    fake_res = _FakeDynamoResource(page_size=2)
    fake_client = _FakeDynamoClient()
    cfg = {
        "AWS_REGION": "us-east-1",
        "USERS_TABLE": "Users",
        "RESTAURANTS_TABLE": "Restaurants",
        "FOOD_ITEMS_TABLE": "FoodItems",
        "ORDERS_TABLE": "Orders",
        "PAYMENTS_TABLE": "Payments",
        "COUPONS_TABLE": "Coupons",
        "AUDIT_LOGS_TABLE": "AuditLogs",
        "SETTINGS_TABLE": "PlatformSettings",
    }
    repos = create_dynamodb_repositories(cfg, resource=fake_res, client=fake_client)

    # Users + duplicate email check
    user = repos.users.create_user(
        {
            "email": "CloudUser@Example.com",
            "full_name": "Cloud User",
            "phone": "+1 555-0100",
            "address": "1 AWS Way",
            "password_hash": generate_password_hash("StrongPass123"),
        }
    )
    assert repos.users.get_user_by_email("clouduser@example.com")["user_id"] == user["user_id"]
    with pytest.raises(DuplicateEmailError):
        repos.users.create_user(
            {
                "email": "clouduser@example.com",
                "full_name": "Dup",
                "password_hash": "hash",
            }
        )

    # Restaurants + reserved keyword ("name") safe update
    rest = repos.restaurants.create_restaurant(
        {"name": "Cloud Kitchen", "cuisine": "Asian", "rating": 4.7, "delivery_time_mins": 25}
    )
    assert isinstance(fake_res.Table("Restaurants").rows[rest["restaurant_id"]]["rating"], Decimal)
    updated_rest = repos.restaurants.update_restaurant(rest["restaurant_id"], {"name": "Cloud Kitchen Pro"})
    assert updated_rest["name"] == "Cloud Kitchen Pro"
    assert "name" in fake_res.Table("Restaurants").last_update_names.values()

    # Create 3 dishes -> tests pagination across page_size=2
    for idx in range(3):
        repos.food_items.create_food_item(
            {
                "restaurant_id": rest["restaurant_id"],
                "name": f"Dish {idx}",
                "category": "Asian",
                "price": 12.50 + idx,
            }
        )
    all_dishes = repos.food_items.list_food_items(restaurant_id=rest["restaurant_id"])
    assert len(all_dishes) == 3
    assert all(isinstance(d["price"], float) for d in all_dishes)

    with pytest.raises(RepositoryError):
        repos.food_items.create_food_item(
            {"restaurant_id": "missing-rest", "name": "Bad", "category": "Asian", "price": 9.99}
        )

    # Orders + status update + GSI query
    order = repos.orders.create_order(
        {
            "user_id": user["user_id"],
            "customer_name": "Cloud User",
            "customer_phone": "+1 555-0100",
            "delivery_address": "1 AWS Way",
            "restaurant_id": rest["restaurant_id"],
            "restaurant_name": "Cloud Kitchen Pro",
            "items": [
                {
                    "item_id": all_dishes[0]["item_id"],
                    "name": "Dish 0",
                    "unit_price": 12.50,
                    "quantity": 2,
                    "line_total": 25.00,
                }
            ],
            "subtotal": 25.00,
            "delivery_fee": 2.99,
            "tax": 1.25,
            "total_amount": 29.24,
            "status": "Pending",
            "status_history": [{"status": "Pending", "timestamp": "2026-01-01T00:00:00Z"}],
            "notification_log": [],
        }
    )
    assert repos.orders.list_orders_by_user(user["user_id"])[0]["order_id"] == order["order_id"]
    upd_order = repos.orders.update_order_status(
        order["order_id"],
        "Confirmed",
        status_history=order["status_history"] + [{"status": "Confirmed", "timestamp": "2026-01-01T00:02:00Z"}],
    )
    assert upd_order["status"] == "Confirmed"
    assert len(repos.orders.list_all_orders(status="Confirmed")) == 1

    # Cascade delete dishes for restaurant
    assert repos.food_items.delete_food_items_by_restaurant(rest["restaurant_id"]) == 3
    assert repos.restaurants.delete_restaurant(rest["restaurant_id"]) is True

    # Payments, Coupons, Settings & AuditLogs DynamoDB roundtrips
    payment = repos.payments.create_payment(
        {
            "order_id": order["order_id"],
            "user_id": user["user_id"],
            "customer_name": "Cloud User",
            "customer_email": user["email"],
            "amount": 29.24,
            "payment_method": "Sandbox Online Payment (Test Gateway)",
            "gateway_provider": "sandbox",
            "status": "Initiated",
        }
    )
    assert isinstance(fake_res.Table("Payments").rows[payment["payment_id"]]["amount"], Decimal)
    assert repos.payments.get_payment_by_order_id(order["order_id"])["payment_id"] == payment["payment_id"]
    assert len(repos.payments.list_payments_by_user(user["user_id"])) == 1
    upd_pay = repos.payments.update_payment(payment["payment_id"], {"status": "Paid"})
    assert upd_pay["status"] == "Paid"

    coupon = repos.coupons.create_coupon(
        {"code": "CLOUD10", "discount_type": "percent", "discount_value": 10.0, "is_active": True}
    )
    assert coupon["code"] == "CLOUD10"
    assert repos.coupons.get_coupon_by_code("cloud10")["discount_value"] == 10.0

    repos.settings.put_setting("pricing", {"tax_rate": 0.075, "delivery_fee": 3.50})
    assert repos.settings.get_setting("pricing")["tax_rate"] == 0.075

    log_entry = repos.audit_logs.create_audit_log(
        {"actor_id": user["user_id"], "actor_role": "admin", "action": "TEST_EVENT"}
    )
    assert repos.audit_logs.list_audit_logs(limit=10)[0]["log_id"] == log_entry["log_id"]

    # Health check ok vs error
    assert repos.health_check()["status"] == "ok"
    err_repos = create_dynamodb_repositories(
        cfg, resource=fake_res, client=_FakeDynamoClient(fail=True)
    )
    assert err_repos.health_check()["status"] == "error"


def test_sns_notifier_disabled_misconfigured_success_and_failure():
    sample_order = {
        "order_id": "12345678-abcd-efgh",
        "restaurant_id": "rest-1",
        "restaurant_name": "Forno & Basil",
        "customer_name": "Maya Lin",
        "customer_phone": "+1 555-0190",
        "delivery_address": "742 Evergreen Terrace",
        "total_amount": 32.50,
    }

    # Disabled
    disabled = SNSNotifier(enabled=False, topic_arn="")
    res_disabled = disabled.notify(sample_order, "Pending")
    assert res_disabled["provider"] == "disabled"
    assert res_disabled["status"] == "skipped"

    # Misconfigured
    misconfigured = SNSNotifier(enabled=True, topic_arn="")
    res_mis = misconfigured.notify(sample_order, "Confirmed")
    assert res_mis["status"] == "misconfigured"

    # Ignored non-trigger status (Preparing)
    assert misconfigured.notify(sample_order, "Preparing")["status"] == "ignored"

    # Real boto3 SNS client stubbed for success & failure
    sns_client = boto3.client(
        "sns",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    topic_arn = "arn:aws:sns:us-east-1:123456789012:savorya-orders"
    notifier = SNSNotifier(enabled=True, topic_arn=topic_arn, client_factory=lambda: sns_client)

    with Stubber(sns_client) as stubber:
        for st in ("Pending", "Confirmed", "Out for Delivery", "Delivered"):
            stubber.add_response(
                "publish",
                {"MessageId": f"msg-{st}"},
                expected_params={
                    "TopicArn": topic_arn,
                    "Subject": ANY,
                    "Message": ANY,
                    "MessageAttributes": ANY,
                },
            )
        for st in ("Pending", "Confirmed", "Out for Delivery", "Delivered"):
            out = notifier.notify(sample_order, st)
            assert out["status"] == "sent"
            assert out["message_id"] == f"msg-{st}"

        # Failure handled gracefully without raising
        stubber.add_client_error("publish", service_error_code="AuthorizationError", service_message="Denied")
        failed = notifier.notify(sample_order, "Confirmed")
        assert failed["status"] == "failed"
        assert "AuthorizationError" in failed["detail"]


def test_checkout_and_admin_survive_sns_failure_gracefully(tmp_path):
    class SnsFailingConfig(TestingConfig):
        LOCAL_DB_PATH = str(tmp_path / "sns_fail.db")
        SNS_ENABLED = True
        SNS_TOPIC_ARN = "arn:aws:sns:us-east-1:123456789012:savorya-orders"

    app = create_app(SnsFailingConfig)
    failing_client = boto3.client(
        "sns",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    notifier = SNSNotifier(
        enabled=True,
        topic_arn=SnsFailingConfig.SNS_TOPIC_ARN,
        client_factory=lambda: failing_client,
    )
    app.extensions["order_notifier"] = notifier

    repos = app.extensions["repos"]
    repos.users.create_user(
        {
            "email": "admin@savorya.local",
            "full_name": "Admin",
            "password_hash": generate_password_hash("AdminPass123!"),
            "role": "admin",
        }
    )
    rest = repos.restaurants.create_restaurant(
        {"name": "Test Kitchen", "cuisine": "Pizza", "address": "10 Main St"}
    )
    dish = repos.food_items.create_food_item(
        {"restaurant_id": rest["restaurant_id"], "name": "Pie", "category": "Pizza", "price": 15.00}
    )

    client = app.test_client()
    client.post(
        "/auth/register",
        data={
            "full_name": "Sam",
            "email": "sam@example.com",
            "phone": "+1 555-0100",
            "address": "90 Cloud Rd",
            "password": "CustomerPass123",
            "confirm_password": "CustomerPass123",
        },
    )
    client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 1})

    with Stubber(failing_client) as stubber:
        stubber.add_client_error("publish", service_error_code="InternalError", service_message="SNS down")
        place_resp = client.post(
            "/checkout",
            data={
                "customer_name": "Sam",
                "customer_phone": "+1 555-0100",
                "delivery_address": "90 Cloud Rd",
                "payment_method": PAYMENT_METHODS[0],
            },
            follow_redirects=False,
        )
        assert place_resp.status_code == 302
        order_id = place_resp.headers["Location"].rsplit("/", 1)[-1]
        order = repos.orders.get_order_by_id(order_id)
        assert order["status"] == "Placed"
        assert order["notification_log"][0]["status"] == "failed"

        client.post("/auth/logout")
        client.post("/admin/login", data={"email": "admin@savorya.local", "password": "AdminPass123!"})

        stubber.add_client_error("publish", service_error_code="InternalError", service_message="SNS down")
        upd_resp = client.post(
            f"/admin/orders/{order_id}/status",
            data={"status": "Confirmed"},
            follow_redirects=True,
        )
        assert upd_resp.status_code == 200
        assert b"Notification warning:" in upd_resp.data
        assert repos.orders.get_order_by_id(order_id)["status"] == "Confirmed"
