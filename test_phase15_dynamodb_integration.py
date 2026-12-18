"""Phase 15 tests: Wire-level botocore Stubber DynamoDB tests, SQLite compatibility parity, and safe startup DB init."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

import boto3
import pytest
from botocore.stub import ANY, Stubber

from app import create_app
from app.aws.clients import create_dynamodb_client, create_dynamodb_resource
from app.aws.dynamodb_setup import build_table_definitions
from app.config import TestingConfig
from app.repositories.base import DuplicateKeyError, RepositoryError
from app.repositories.dynamodb_repo import (
    DynamoDBAuditLogRepository,
    DynamoDBCouponRepository,
    DynamoDBPaymentRepository,
    DynamoDBUserRepository,
    create_dynamodb_repositories,
)
from app.repositories.local_sqlite import create_sqlite_repositories
from app.services.seed_service import bootstrap_first_deployment
from app.services.settings_service import get_financial_settings
from scripts.migrate_sqlite_to_dynamodb import migrate_sqlite_to_dynamodb
from tests.test_phase6_aws import _FakeDynamoClient, _FakeDynamoResource
from tests.test_phase8_razorpay_and_aws_ops import _MockRazorpayClient


def test_clients_read_aws_region_and_env_without_hardcoded_credentials(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIATESTONLY00000001")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-only-secret-not-real")
    client = create_dynamodb_client({"AWS_REGION": "ap-south-1"})
    res = create_dynamodb_resource({"AWS_REGION": "ap-south-1"})
    assert client.meta.region_name == "ap-south-1"
    assert res.meta.client.meta.region_name == "ap-south-1"


def test_boto3_stubber_wire_level_dynamodb_queries_and_error_wrapping():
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
    defs = {d["TableName"]: d for d in build_table_definitions(cfg)}
    pay_gsis = {g["IndexName"]: g["KeySchema"] for g in defs["Payments"]["GlobalSecondaryIndexes"]}
    assert "status-payments-index" in pay_gsis

    ddb_res = boto3.resource(
        "dynamodb",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    users_table = ddb_res.Table("Users")
    payments_table = ddb_res.Table("Payments")
    coupons_table = ddb_res.Table("Coupons")
    audit_table = ddb_res.Table("AuditLogs")

    with Stubber(ddb_res.meta.client) as stubber:
        # 1. User query via email-index
        stubber.add_response(
            "query",
            {
                "Items": [
                    {
                        "user_id": {"S": "u-1"},
                        "email": {"S": "wire@example.com"},
                        "full_name": {"S": "Wire Tester"},
                        "password_hash": {"S": "h"},
                        "is_active": {"BOOL": True},
                        "created_at": {"S": "2026-01-01T00:00:00Z"},
                        "updated_at": {"S": "2026-01-01T00:00:00Z"},
                    }
                ]
            },
            expected_params={
                "TableName": "Users",
                "IndexName": "email-index",
                "KeyConditionExpression": ANY,
                "Limit": 1,
            },
        )
        u_repo = DynamoDBUserRepository(users_table)
        fetched_user = u_repo.get_user_by_email("WIRE@Example.com")
        assert fetched_user is not None and fetched_user["user_id"] == "u-1"

        # 2. Payments filtered via status-payments-index GSI
        stubber.add_response(
            "query",
            {
                "Items": [
                    {
                        "payment_id": {"S": "p-1"},
                        "order_id": {"S": "o-1"},
                        "user_id": {"S": "u-1"},
                        "amount": {"N": "29.5"},
                        "refund_amount": {"N": "0"},
                        "payment_method": {"S": "UPI (Razorpay)"},
                        "status": {"S": "Paid"},
                        "created_at": {"S": "2026-01-01T01:00:00Z"},
                    }
                ]
            },
            expected_params={
                "TableName": "Payments",
                "IndexName": "status-payments-index",
                "KeyConditionExpression": ANY,
                "ScanIndexForward": False,
            },
        )
        p_repo = DynamoDBPaymentRepository(payments_table)
        paid_rows = p_repo.list_all_payments(status="Paid")
        assert len(paid_rows) == 1 and paid_rows[0]["amount"] == 29.5

        # 3. PutItem sends Decimal wire value and raises RepositoryError on AccessDenied
        stubber.add_response(
            "put_item",
            {},
            expected_params={"TableName": "Coupons", "Item": ANY, "ConditionExpression": ANY},
        )
        c_repo = DynamoDBCouponRepository(coupons_table)
        created = c_repo.create_coupon(
            {"code": "WIRE10", "discount_type": "percent", "discount_value": 10.0}
        )
        assert created["code"] == "WIRE10"

        stubber.add_client_error(
            "put_item",
            service_error_code="AccessDeniedException",
            service_message="Denied",
        )
        a_repo = DynamoDBAuditLogRepository(audit_table)
        with pytest.raises(RepositoryError):
            a_repo.create_audit_log({"action": "BLOCKED_WRITE"})


def test_dynamodb_compatibility_fixes_settings_migration_and_guards(tmp_path):
    sqlite_path = str(tmp_path / "compat_src.db")
    sqlite_repos = create_sqlite_repositories(sqlite_path)

    fake_res = _FakeDynamoResource(page_size=25)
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
        "TAX_RATE": 0.08,
        "DELIVERY_FEE": 4.50,
        "FREE_DELIVERY_THRESHOLD": 40.0,
    }
    ddb_repos = create_dynamodb_repositories(cfg, resource=fake_res, client=fake_client)

    # Empty/None guards match across SQLite and DynamoDB
    for r in (sqlite_repos, ddb_repos):
        assert r.users.get_user_by_email(None) is None
        assert r.users.get_user_by_email("   ") is None
        assert r.coupons.get_coupon_by_code(None) is None
        assert r.coupons.get_coupon_by_code("") is None
        assert r.coupons.delete_coupon(None) is False
        assert r.coupons.delete_coupon("  ") is False

    # bootstrap_first_deployment writes PRICING_SETTING_KEY ("pricing") readable by settings_service
    seed_out = bootstrap_first_deployment(sqlite_repos, cfg)
    assert seed_out["already_seeded"] is False
    fin = get_financial_settings(sqlite_repos.settings, {})
    assert fin["tax_rate"] == 0.08
    assert fin["delivery_fee"] == 4.50

    # Migration preserves pricing, categories, initial_seed, AND south_indian_seed_v1 with non-empty updated_at
    mig = migrate_sqlite_to_dynamodb(sqlite_path, cfg, resource=fake_res)
    assert mig["PlatformSettings"]["migrated"] == 4
    assert ddb_repos.settings.get_setting("initial_seed")["completed"] is True
    assert ddb_repos.settings.get_setting("south_indian_seed_v1")["completed"] is True
    ddb_fin = get_financial_settings(ddb_repos.settings, {})
    assert ddb_fin["tax_rate"] == 0.08

    # Explicit duplicate PK raises DuplicateKeyError in DynamoDB matching SQLite integrity checks
    rest = ddb_repos.restaurants.create_restaurant(
        {"restaurant_id": "rest-fixed-1", "name": "Fixed", "cuisine": "Pizza"}
    )
    with pytest.raises(DuplicateKeyError):
        ddb_repos.restaurants.create_restaurant(
            {"restaurant_id": "rest-fixed-1", "name": "Fixed 2", "cuisine": "Pizza"}
        )

    dish = ddb_repos.food_items.create_food_item(
        {"item_id": "item-fixed-1", "restaurant_id": rest["restaurant_id"], "name": "Pie", "category": "Pizza", "price": 12.0}
    )
    with pytest.raises(DuplicateKeyError):
        ddb_repos.food_items.create_food_item(
            {"item_id": "item-fixed-1", "restaurant_id": rest["restaurant_id"], "name": "Pie 2", "category": "Pizza", "price": 12.0}
        )
    with pytest.raises(RepositoryError, match="Category is required"):
        ddb_repos.food_items.create_food_item(
            {"restaurant_id": rest["restaurant_id"], "name": "No Cat", "category": "   ", "price": 12.0}
        )

    u = ddb_repos.users.create_user({"email": "paydup@example.com", "full_name": "Pay Dup", "password_hash": "h"})
    pay = ddb_repos.payments.create_payment(
        {"payment_id": "pay-fixed-1", "order_id": "o-1", "user_id": u["user_id"], "amount": 12.0, "payment_method": "Cash on Delivery"}
    )
    assert pay["payment_id"] == "pay-fixed-1"
    with pytest.raises(DuplicateKeyError):
        ddb_repos.payments.create_payment(
            {"payment_id": "pay-fixed-1", "order_id": "o-2", "user_id": u["user_id"], "amount": 12.0, "payment_method": "Cash on Delivery"}
        )
    assert dish["item_id"] == "item-fixed-1"


def test_opt_in_startup_database_initialization_creates_tables_and_seeds_once(tmp_path, monkeypatch):
    fake_res = _FakeDynamoResource(page_size=25)
    fake_client = _FakeDynamoClient(fail=True)
    ensure_calls: list[str] = []

    def _fake_ensure(client, cfg, wait_for_active=True):
        ensure_calls.append("called")
        fake_client.fail = False
        return {"created": ["Users", "Restaurants"], "skipped": []}

    class StartupBootConfig(TestingConfig):
        TESTING = False
        WTF_CSRF_ENABLED = False
        FLASK_ENV = "production"
        STORAGE_BACKEND = "dynamodb"
        AUTO_CREATE_TABLES = True
        AUTO_SEED_ON_START = True
        AWS_REGION = "us-east-1"
        SECRET_KEY = "prod-startup-session-secret-0123456789"
        PAYMENT_SIGNING_SECRET = "prod-startup-hmac-secret-0123456789"
        LOCAL_DB_PATH = str(tmp_path / "unused.db")

    monkeypatch.setenv("ADMIN_EMAIL", "startup.admin@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "StartAdmin123!")

    with (
        patch("app.build_repositories", side_effect=lambda cfg: create_dynamodb_repositories(cfg, resource=fake_res, client=fake_client)),
        patch("app.create_dynamodb_client", return_value=fake_client),
        patch("app.ensure_dynamodb_tables", side_effect=_fake_ensure),
    ):
        app = create_app(StartupBootConfig)

    assert len(ensure_calls) == 1
    repos = app.extensions["repos"]
    assert len(repos.restaurants.list_restaurants()) == 12
    assert repos.users.get_user_by_email("startup.admin@example.com") is not None

    # Second app boot skips table creation because health_check() returns ok and skips re-seeding
    ensure_calls.clear()
    with (
        patch("app.build_repositories", side_effect=lambda cfg: create_dynamodb_repositories(cfg, resource=fake_res, client=fake_client)),
        patch("app.ensure_dynamodb_tables", side_effect=_fake_ensure),
    ):
        app2 = create_app(StartupBootConfig)
    assert ensure_calls == []
    assert len(app2.extensions["repos"].restaurants.list_restaurants()) == 12
