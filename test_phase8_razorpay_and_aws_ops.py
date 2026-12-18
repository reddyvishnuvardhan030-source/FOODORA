"""Phase 8 tests: Official Razorpay SDK checkout/verify/duplicate/refund, EC2 ProxyFix, and AWS migration/readiness."""

from __future__ import annotations

import hashlib
import hmac
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import razorpay
from botocore.exceptions import NoCredentialsError
from werkzeug.security import generate_password_hash

from app import create_app
from app.config import TestingConfig
from app.repositories.dynamodb_repo import create_dynamodb_repositories
from app.services.payment_service import is_razorpay_configured
from scripts.migrate_sqlite_to_dynamodb import migrate_sqlite_to_dynamodb
from scripts.verify_aws_readiness import inspect_aws_readiness
from tests.test_phase6_aws import _FakeDynamoClient, _FakeDynamoResource


def _razorpay_sig(order_id: str, payment_id: str, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


class _MockRazorpayClient:
    """Pairs official razorpay.Client signature verification with deterministic test HTTP endpoints."""

    def __init__(self, key_id: str, key_secret: str, *, fetch_amount: int | None = None, fail_create: bool = False):
        self.real_sdk = razorpay.Client(auth=(key_id, key_secret))
        self.key_secret = key_secret
        self.fetch_amount = fetch_amount
        self.fail_create = fail_create
        self.created_orders: list[dict] = []
        self.refunds: list[tuple[str, dict]] = []
        self._last_amount = 0
        self._last_order_id = "order_rzp_test_1001"
        self.utility = self.real_sdk.utility
        self.order = SimpleNamespace(create=self._create_order)
        self.payment = SimpleNamespace(
            fetch=self._fetch_payment,
            capture=self._capture_payment,
            refund=self._refund_payment,
        )

    def _create_order(self, data: dict) -> dict:
        if self.fail_create:
            raise RuntimeError("Simulated Razorpay API timeout")
        self._last_amount = int(data["amount"])
        self._last_order_id = f"order_rzp_test_{len(self.created_orders) + 1001}"
        resp = {
            "id": self._last_order_id,
            "amount": self._last_amount,
            "currency": data["currency"],
            "receipt": data["receipt"],
            "status": "created",
        }
        self.created_orders.append(resp)
        return resp

    def _fetch_payment(self, payment_id: str) -> dict:
        return {
            "id": payment_id,
            "order_id": self._last_order_id,
            "amount": self.fetch_amount if self.fetch_amount is not None else self._last_amount,
            "status": "captured",
        }

    def _capture_payment(self, payment_id: str, amount: int) -> dict:
        return {"id": payment_id, "order_id": self._last_order_id, "amount": amount, "status": "captured"}

    def _refund_payment(self, payment_id: str, data: dict) -> dict:
        self.refunds.append((payment_id, data))
        return {"id": f"rfnd_rzp_test_{len(self.refunds)}", "payment_id": payment_id, "amount": data["amount"]}


def test_razorpay_mode_and_live_key_safety_guards():
    assert is_razorpay_configured({"RAZORPAY_ENABLED": False, "RAZORPAY_KEY_ID": "rzp_test_1", "RAZORPAY_KEY_SECRET": "sec"}) is False
    assert is_razorpay_configured({"RAZORPAY_ENABLED": True, "RAZORPAY_MODE": "test", "RAZORPAY_KEY_ID": "rzp_test_123", "RAZORPAY_KEY_SECRET": "sec"}) is True
    # Live keys blocked unless explicitly allowed in live mode
    assert is_razorpay_configured({"RAZORPAY_ENABLED": True, "RAZORPAY_MODE": "test", "RAZORPAY_KEY_ID": "rzp_live_123", "RAZORPAY_KEY_SECRET": "sec"}) is False
    assert is_razorpay_configured({"RAZORPAY_ENABLED": True, "RAZORPAY_MODE": "live", "RAZORPAY_ALLOW_LIVE": False, "RAZORPAY_KEY_ID": "rzp_live_123", "RAZORPAY_KEY_SECRET": "sec"}) is False
    assert is_razorpay_configured({"RAZORPAY_ENABLED": True, "RAZORPAY_MODE": "live", "RAZORPAY_ALLOW_LIVE": True, "RAZORPAY_KEY_ID": "rzp_live_123", "RAZORPAY_KEY_SECRET": "sec"}) is True
    # Live mode refuses test keys
    assert is_razorpay_configured({"RAZORPAY_ENABLED": True, "RAZORPAY_MODE": "live", "RAZORPAY_ALLOW_LIVE": True, "RAZORPAY_KEY_ID": "rzp_test_123", "RAZORPAY_KEY_SECRET": "sec"}) is False


def test_razorpay_end_to_end_verification_duplicate_callbacks_failure_and_refund(tmp_path):
    key_id = "rzp_test_AuditKey1234"
    key_secret = "rzp_test_SecretValueForHmac999"

    class RazorpayTestConfig(TestingConfig):
        LOCAL_DB_PATH = str(tmp_path / "rzp.db")
        RAZORPAY_ENABLED = True
        RAZORPAY_MODE = "test"
        RAZORPAY_ALLOW_LIVE = False
        RAZORPAY_KEY_ID = key_id
        RAZORPAY_KEY_SECRET = key_secret
        RAZORPAY_CURRENCY = "USD"
        TRUST_PROXY = True

    app = create_app(RazorpayTestConfig)
    mock_client = _MockRazorpayClient(key_id, key_secret)
    app.extensions["razorpay_client_factory"] = lambda kid, sec: mock_client
    sns_events: list[str] = []
    app.extensions["order_notifier"] = lambda order, st: (
        sns_events.append(st) or {"event": st, "provider": "stub", "status": "sent", "detail": "ok", "timestamp": "2026-01-01T00:00:00Z"}
    )

    repos = app.extensions["repos"]
    repos.users.create_user(
        {"email": "adm@savorya.local", "full_name": "Ops Admin", "password_hash": generate_password_hash("AdminPass123!"), "role": "admin"}
    )
    rest = repos.restaurants.create_restaurant({"name": "RZP Kitchen", "cuisine": "Pizza", "address": "10 Main St", "is_active": True})
    dish = repos.food_items.create_food_item({"restaurant_id": rest["restaurant_id"], "name": "Diavola Pie", "category": "Pizza", "price": 18.00})

    client = app.test_client()
    client.post(
        "/auth/register",
        data={
            "full_name": "Riya Patel",
            "email": "riya@example.com",
            "phone": "+1 555-0188",
            "address": "42 Cloud Ave",
            "password": "CustomerPass123",
            "confirm_password": "CustomerPass123",
        },
    )
    client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 2})  # $36 -> free delivery + 1.80 tax = $37.80 (3780 cents)

    # Checkout creates Razorpay order on backend
    co_resp = client.post(
        "/checkout",
        data={
            "customer_name": "Riya Patel",
            "customer_phone": "+1 555-0188",
            "delivery_address": "42 Cloud Ave",
            "payment_method": "Razorpay Online Payment",
        },
        follow_redirects=False,
    )
    assert co_resp.status_code == 302
    assert "/payments/razorpay/" in co_resp.headers["Location"]
    payment_id = co_resp.headers["Location"].rsplit("/", 1)[-1]
    payment = repos.payments.get_payment_by_id(payment_id)
    assert payment["gateway_provider"] == "razorpay"
    assert payment["gateway_order_id"] == "order_rzp_test_1001"
    assert mock_client.created_orders[-1]["amount"] == 3780

    # Render Razorpay checkout page: public key shown, secret NEVER exposed
    rzp_page = client.get(f"/payments/razorpay/{payment_id}")
    assert rzp_page.status_code == 200
    assert key_id.encode() in rzp_page.data
    assert key_secret.encode() not in rzp_page.data

    # Forged signature & mismatched order ID rejected (400)
    bad_sig = client.post(
        f"/payments/razorpay/{payment_id}/verify",
        json={"razorpay_order_id": "order_rzp_test_1001", "razorpay_payment_id": "pay_bad1", "razorpay_signature": "forged"},
    )
    assert bad_sig.status_code == 400
    bad_ord = client.post(
        f"/payments/razorpay/{payment_id}/verify",
        json={"razorpay_order_id": "order_wrong", "razorpay_payment_id": "pay_bad1", "razorpay_signature": _razorpay_sig("order_wrong", "pay_bad1", key_secret)},
    )
    assert bad_ord.status_code == 400

    # Simulate failure -> retry creates new Razorpay order -> simulate verified success
    fail_cb = client.post(
        f"/payments/razorpay/{payment_id}/failed",
        json={"razorpay_order_id": "order_rzp_test_1001", "error_code": "BAD_CARD", "error_description": "Declined"},
    )
    assert fail_cb.status_code == 200
    order_id = payment["order_id"]
    assert repos.orders.get_order_by_id(order_id)["status"] == "Payment Failed"

    retry_resp = client.post(f"/orders/{order_id}/retry-payment", follow_redirects=False)
    assert retry_resp.status_code == 302
    assert "/payments/razorpay/" in retry_resp.headers["Location"]
    pay2_id = retry_resp.headers["Location"].rsplit("/", 1)[-1]
    pay2 = repos.payments.get_payment_by_id(pay2_id)
    assert pay2["gateway_order_id"] == "order_rzp_test_1002"

    # Mismatched backend fetched amount blocked cleanly before verification succeeds
    mock_client.fetch_amount = 100
    amt_mismatch = client.post(
        f"/payments/razorpay/{pay2_id}/verify",
        json={
            "razorpay_order_id": "order_rzp_test_1002",
            "razorpay_payment_id": "pay_rzp_ok_777",
            "razorpay_signature": _razorpay_sig("order_rzp_test_1002", "pay_rzp_ok_777", key_secret),
        },
    )
    assert amt_mismatch.status_code == 400
    mock_client.fetch_amount = None

    # Valid signature & matching amount succeeds
    ok_cb = client.post(
        f"/payments/razorpay/{pay2_id}/verify",
        json={
            "razorpay_order_id": "order_rzp_test_1002",
            "razorpay_payment_id": "pay_rzp_ok_777",
            "razorpay_signature": _razorpay_sig("order_rzp_test_1002", "pay_rzp_ok_777", key_secret),
        },
    )
    assert ok_cb.status_code == 200
    assert ok_cb.get_json()["duplicate"] is False
    assert repos.orders.get_order_by_id(order_id)["status"] == "Placed"
    assert repos.orders.get_order_by_id(order_id)["payment_status"] == "Paid"
    assert sns_events == ["Placed"]

    # Duplicate callback replay returns idempotent duplicate=True without second SNS or duplicate history
    dup_cb = client.post(
        f"/payments/razorpay/{pay2_id}/verify",
        json={
            "razorpay_order_id": "order_rzp_test_1002",
            "razorpay_payment_id": "pay_rzp_ok_777",
            "razorpay_signature": _razorpay_sig("order_rzp_test_1002", "pay_rzp_ok_777", key_secret),
        },
    )
    assert dup_cb.status_code == 200
    assert dup_cb.get_json()["duplicate"] is True
    assert sns_events == ["Placed"]

    # Conflicting different payment_id on already-Paid order is rejected
    conflict_cb = client.post(
        f"/payments/razorpay/{pay2_id}/verify",
        json={
            "razorpay_order_id": "order_rzp_test_1002",
            "razorpay_payment_id": "pay_rzp_other_999",
            "razorpay_signature": _razorpay_sig("order_rzp_test_1002", "pay_rzp_other_999", key_secret),
        },
    )
    assert conflict_cb.status_code == 400

    # PDF receipt download succeeds with 200 after verified Razorpay payment
    pdf_resp = client.get(f"/orders/{order_id}/receipt.pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.data.startswith(b"%PDF-1.4")

    # Admin login + ProxyFix forwarded IP check + Razorpay Refund execution
    client.post("/auth/logout")
    client.post("/admin/login", data={"email": "adm@savorya.local", "password": "AdminPass123!"})
    client.post(
        f"/admin/orders/{order_id}/refund",
        data={"action": "complete", "reason": "Customer requested cancellation"},
        headers={"X-Forwarded-For": "203.0.113.42", "X-Forwarded-Proto": "https"},
    )
    assert mock_client.refunds[-1][0] == "pay_rzp_ok_777"
    assert mock_client.refunds[-1][1]["amount"] == 3780
    updated_pay = repos.payments.get_payment_by_id(pay2_id)
    assert updated_pay["status"] == "Refunded"
    assert updated_pay["refund_reference"] == "rfnd_rzp_test_1"
    refund_audit = repos.audit_logs.list_audit_logs(limit=10)[0]
    assert refund_audit["ip_address"] == "203.0.113.42"


def test_sqlite_to_dynamodb_migration_and_aws_readiness_preflight(tmp_path):
    class LocalTestConfig(TestingConfig):
        LOCAL_DB_PATH = str(tmp_path / "src.db")

    app = create_app(LocalTestConfig)
    repos = app.extensions["repos"]
    repos.users.create_user({"email": "mig@example.com", "full_name": "Mig User", "password_hash": "h", "role": "customer"})
    rest = repos.restaurants.create_restaurant({"name": "Mig Kitchen", "cuisine": "Asian", "address": "1 St"})
    repos.food_items.create_food_item({"restaurant_id": rest["restaurant_id"], "name": "Ramen", "category": "Asian", "price": 14.50})

    fake_res = _FakeDynamoResource(page_size=25)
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

    first = migrate_sqlite_to_dynamodb(LocalTestConfig.LOCAL_DB_PATH, cfg, resource=fake_res)
    assert first["Users"]["migrated"] == 1
    assert first["Restaurants"]["migrated"] == 1
    assert first["FoodItems"]["migrated"] == 1

    # Second run is idempotent (skips existing PKs)
    second = migrate_sqlite_to_dynamodb(LocalTestConfig.LOCAL_DB_PATH, cfg, resource=fake_res)
    assert second["Users"]["skipped"] == 1
    assert second["Users"]["migrated"] == 0

    ddb_repos = create_dynamodb_repositories(cfg, resource=fake_res, client=_FakeDynamoClient())
    assert ddb_repos.users.get_user_by_email("mig@example.com")["full_name"] == "Mig User"
    assert ddb_repos.food_items.list_food_items(restaurant_id=rest["restaurant_id"])[0]["price"] == 14.50

    # Verify readiness script reports missing credentials honestly without inventing AWS access
    with patch("scripts.verify_aws_readiness.boto3.client") as mock_boto_client:
        mock_boto_client.return_value.get_caller_identity.side_effect = NoCredentialsError()
        res = inspect_aws_readiness(cfg)
        assert res["credentials"]["status"] == "not_configured"


def test_local_mode_runs_completely_without_aws_or_razorpay_credentials(tmp_path, monkeypatch):
    for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_WEB_IDENTITY_TOKEN_FILE"):
        monkeypatch.delenv(var, raising=False)

    class ZeroCredLocalConfig(TestingConfig):
        LOCAL_DB_PATH = str(tmp_path / "zero_cred_local.db")
        STORAGE_BACKEND = "local"
        SNS_ENABLED = False
        RAZORPAY_ENABLED = False

    app = create_app(ZeroCredLocalConfig)
    c = app.test_client()
    health = c.get("/health").get_json()
    assert health["status"] == "healthy"
    assert health["storage"]["backend"] == "local_sqlite"
    assert health["notifications"]["sns_enabled"] is False
    assert health["razorpay"] == {"configured": False, "mode": "test"}

    # Full local order & receipt works without any AWS or Razorpay credentials
    repos = app.extensions["repos"]
    r = repos.restaurants.create_restaurant({"name": "Local Only Kitchen", "cuisine": "Pizza", "address": "1 Local Way"})
    d = repos.food_items.create_food_item({"restaurant_id": r["restaurant_id"], "name": "Local Pie", "category": "Pizza", "price": 12.00})
    c.post("/auth/register", data={"full_name": "Local User", "email": "local@example.com", "phone": "+1 555-0111", "address": "10 Local St", "password": "LocalUser123!", "confirm_password": "LocalUser123!"})
    c.post("/api/cart/add", json={"item_id": d["item_id"], "quantity": 1})
    resp = c.post("/checkout", data={"customer_name": "Local User", "customer_phone": "+1 555-0111", "delivery_address": "10 Local St", "payment_method": "Cash on Delivery"}, follow_redirects=False)
    assert resp.status_code == 302
    oid = resp.headers["Location"].rsplit("/", 1)[-1]
    assert c.get(f"/orders/{oid}/receipt.pdf").data.startswith(b"%PDF-1.4")

