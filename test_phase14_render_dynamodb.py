"""Phase 14 tests: Render production readiness, configurable uploads, DynamoDB E2E flows, and idempotent seeding."""

from __future__ import annotations

import hashlib
import hmac
import io
from pathlib import Path
from unittest.mock import patch

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.config import BASE_DIR, TestingConfig
from app.repositories.base import RepositoryError
from app.repositories.dynamodb_repo import create_dynamodb_repositories
from app.services.seed_service import bootstrap_first_deployment
from tests.test_phase6_aws import _FakeDynamoClient, _FakeDynamoResource
from tests.test_phase8_razorpay_and_aws_ops import _MockRazorpayClient


_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _rzp_sig(order_id: str, payment_id: str, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


class _CountingDynamoClient(_FakeDynamoClient):
    def __init__(self, fail: bool = False) -> None:
        super().__init__(fail=fail)
        self.describe_calls = 0

    def describe_table(self, TableName: str):
        self.describe_calls += 1
        return super().describe_table(TableName)


def test_render_deployment_artifacts_exist_and_avoid_hardcoded_secrets():
    py_ver = (BASE_DIR / ".python-version").read_text(encoding="utf-8").strip()
    assert py_ver == "3.12"

    render_yaml = (BASE_DIR / "render.yaml").read_text(encoding="utf-8")
    assert "pip install -r requirements.txt" in render_yaml
    assert "scripts/render_bootstrap.py" in render_yaml
    assert "gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 4" in render_yaml
    assert "run:app" in render_yaml
    assert "healthCheckPath: /health" in render_yaml
    assert "STORAGE_BACKEND" in render_yaml and "dynamodb" in render_yaml
    assert "FLASK_ENV" in render_yaml and "production" in render_yaml
    assert "RAZORPAY_CURRENCY" in render_yaml and "INR" in render_yaml
    assert "rzp_live_" not in render_yaml
    assert "AKIA" not in render_yaml


def test_custom_upload_folder_serves_uploaded_media_and_preserves_static_assets(tmp_path: Path):
    custom_uploads = tmp_path / "persistent_uploads"

    class UploadConfig(TestingConfig):
        LOCAL_DB_PATH = str(tmp_path / "upload_test.db")
        UPLOAD_FOLDER = str(custom_uploads)

    app = create_app(UploadConfig)
    client = app.test_client()
    repos = app.extensions["repos"]

    # Existing static assets still load with 200
    assert client.get("/static/css/main.css").status_code == 200
    assert client.get("/static/img/favicon.svg").status_code == 200

    # Register & upload profile photo into custom env UPLOAD_FOLDER
    client.post(
        "/auth/register",
        data={
            "full_name": "Upload Tester",
            "email": "upload.render@example.com",
            "phone": "+1 555-8080",
            "address": "12 Disk Ave",
            "password": "StrongPass123!",
            "confirm_password": "StrongPass123!",
        },
    )
    up_resp = client.post(
        "/auth/profile",
        data={
            "action": "profile",
            "full_name": "Upload Tester",
            "phone": "+1 555-8080",
            "address": "12 Disk Ave",
            "profile_photo_file": (io.BytesIO(_TINY_PNG), "avatar.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=False,
    )
    assert up_resp.status_code == 302
    user = repos.users.get_user_by_email("upload.render@example.com")
    photo_url = user["profile_photo_url"]
    assert photo_url.startswith("/uploads/profiles/")
    assert any(custom_uploads.rglob("*.png"))

    served = client.get(photo_url)
    assert served.status_code == 200
    assert served.data.startswith(b"\x89PNG")


def test_dynamodb_cascade_effective_price_employee_lookup_and_integer_normalization():
    fake_res = _FakeDynamoResource(page_size=2)
    fake_client = _CountingDynamoClient()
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

    emp = repos.users.create_user(
        {
            "email": "emp.ddb@example.com",
            "full_name": "DDB Staff",
            "password_hash": generate_password_hash("StaffPass123!"),
            "role": "employee",
            "employee_id": "emp-909",
        }
    )
    fetched_emp = repos.users.get_user_by_employee_id("EMP-909")
    assert fetched_emp is not None and fetched_emp["user_id"] == emp["user_id"]

    rest = repos.restaurants.create_restaurant(
        {"name": "Cloud Bistro", "cuisine": "Pizza", "address": "1 Main St"}
    )
    dish = repos.food_items.create_food_item(
        {
            "restaurant_id": rest["restaurant_id"],
            "name": "Dynamo Pizza",
            "category": "Pizza",
            "price": 20.00,
            "discounted_price": 16.00,
        }
    )
    assert dish["effective_price"] == 16.00

    # Updating price/discounted_price updates effective_price cleanly in DynamoDB too
    updated_dish = repos.food_items.update_food_item(
        dish["item_id"], {"price": 24.00, "discounted_price": 19.50}
    )
    assert updated_dish is not None
    assert updated_dish["effective_price"] == 19.50
    raw_stored = fake_res.Table("FoodItems").rows[dish["item_id"]]
    assert float(raw_stored["effective_price"]) == 19.50

    with pytest.raises(RepositoryError):
        repos.food_items.update_food_item(dish["item_id"], {"restaurant_id": "nonexistent-rest"})

    # Integral values inside nested structures preserve int types on read
    order = repos.orders.create_order(
        {
            "user_id": emp["user_id"],
            "customer_name": "Buyer",
            "customer_phone": "+1 555-0000",
            "delivery_address": "1 Cloud Blvd",
            "restaurant_id": rest["restaurant_id"],
            "restaurant_name": "Cloud Bistro",
            "items": [
                {"item_id": dish["item_id"], "name": "Dynamo Pizza", "unit_price": 19.50, "quantity": 2, "line_total": 39.00}
            ],
            "subtotal": 39.00,
            "delivery_fee": 0.00,
            "tax": 1.95,
            "total_amount": 40.95,
            "tracking_data": {"eta_minutes": 25, "progress_pct": 15},
            "status_history": [{"status": "Placed", "timestamp": "2026-01-01T00:00:00Z"}],
            "notification_log": [],
        }
    )
    fetched_order = repos.orders.get_order_by_id(order["order_id"])
    assert type(fetched_order["items"][0]["quantity"]) is int
    assert type(fetched_order["tracking_data"]["eta_minutes"]) is int
    updated_order = repos.orders.update_order_fields(order["order_id"], {"notes": "Gate 4"})
    assert updated_order["notes"] == "Gate 4"

    # Deleting restaurant directly via repository cascades to FoodItems
    assert repos.restaurants.delete_restaurant(rest["restaurant_id"]) is True
    assert repos.food_items.list_food_items(restaurant_id=rest["restaurant_id"]) == []


def test_isolated_dynamodb_end_to_end_seed_auth_cart_checkout_razorpay_and_prod_health(tmp_path, monkeypatch):
    fake_res = _FakeDynamoResource(page_size=10)
    fake_client = _CountingDynamoClient()
    key_id = "rzp_test_RenderDdb01"
    key_secret = "rzp_test_RenderSecret01"
    mock_rzp = _MockRazorpayClient(key_id, key_secret)

    class RenderProdDdbConfig(TestingConfig):
        FLASK_ENV = "production"
        TESTING = True
        STORAGE_BACKEND = "dynamodb"
        AWS_REGION = "us-east-1"
        LOCAL_DB_PATH = str(tmp_path / "unused_sqlite.db")
        UPLOAD_FOLDER = str(tmp_path / "render_uploads")
        SECRET_KEY = "prod-render-session-secret-0123456789abcdef"
        PAYMENT_SIGNING_SECRET = "prod-render-hmac-secret-0123456789abcdef"
        RAZORPAY_ENABLED = True
        RAZORPAY_MODE = "test"
        RAZORPAY_ALLOW_LIVE = False
        RAZORPAY_KEY_ID = key_id
        RAZORPAY_KEY_SECRET = key_secret
        RAZORPAY_CURRENCY = "INR"

    monkeypatch.setenv("ADMIN_EMAIL", "render.admin@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "RenderAdmin123!")

    def _build_fake_ddb(cfg):
        return create_dynamodb_repositories(cfg, resource=fake_res, client=fake_client)

    with patch("app.build_repositories", side_effect=_build_fake_ddb):
        app = create_app(RenderProdDdbConfig)

    app.extensions["razorpay_client_factory"] = lambda kid, sec: mock_rzp
    repos = app.extensions["repos"]
    assert repos.backend_name == "dynamodb"

    # First-deployment seeding creates all 12 restaurants (6 base + 6 South Indian), 70 dishes, SAVE10, and admin
    from app.services.seed_service import SAMPLE_RESTAURANTS, SOUTH_INDIAN_RESTAURANTS

    expected_rests = len(SAMPLE_RESTAURANTS) + len(SOUTH_INDIAN_RESTAURANTS)
    expected_items = sum(len(r["items"]) for r in SAMPLE_RESTAURANTS) + sum(
        len(r["items"]) for r in SOUTH_INDIAN_RESTAURANTS
    )

    first_seed = bootstrap_first_deployment(repos, app.config)
    assert first_seed["already_seeded"] is False
    assert first_seed["restaurants_created"] == expected_rests
    assert first_seed["items_created"] == expected_items
    assert first_seed["admin_created"] == 1
    assert repos.coupons.get_coupon_by_code("SAVE10") is not None

    # Simulate admin deleting 1 sample restaurant; subsequent restarts MUST NOT resurrect it
    forno = next(r for r in repos.restaurants.list_restaurants() if r["name"] == "Forno & Basil")
    repos.restaurants.delete_restaurant(forno["restaurant_id"])
    second_seed = bootstrap_first_deployment(repos, app.config)
    assert second_seed["already_seeded"] is True
    assert second_seed["restaurants_created"] == 0
    assert len(repos.restaurants.list_restaurants()) == expected_rests - 1

    client = app.test_client()

    # Homepage does NOT invoke heavy DescribeTable health checks on DynamoDB
    calls_before_home = fake_client.describe_calls
    home_resp = client.get("/")
    assert home_resp.status_code == 200
    assert fake_client.describe_calls == calls_before_home

    # Production health check works and sanitizes error details on failure
    h_ok = client.get("/health")
    assert h_ok.status_code == 200
    h_data = h_ok.get_json()
    assert h_data["status"] == "healthy"
    assert h_data["storage"]["backend"] == "dynamodb"
    assert h_data["storage"]["tables_active"] == 8
    assert "error" not in h_data["storage"]

    fake_client.fail = True
    h_fail = client.get("/health")
    assert h_fail.status_code == 503
    assert h_fail.get_json()["storage"]["error"] == "Database connectivity check failed."
    fake_client.fail = False

    # Production mode blocks Sandbox mock payment and supports Razorpay INR E2E over DynamoDB
    client.post(
        "/auth/register",
        data={
            "full_name": "Render Cloud Buyer",
            "email": "cloud.buyer@example.com",
            "phone": "+91 9811122233",
            "address": "100 Cyber Hub, Gurugram",
            "password": "StrongPass123!",
            "confirm_password": "StrongPass123!",
        },
    )
    dish = repos.food_items.list_food_items(available_only=True)[0]
    client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 2})
    client.post("/api/cart/coupon", json={"coupon_code": "SAVE10"})

    # Mock sandbox rejected in production
    co_mock = client.post(
        "/checkout",
        data={
            "customer_name": "Render Cloud Buyer",
            "customer_phone": "+91 9811122233",
            "delivery_address": "100 Cyber Hub, Gurugram",
            "payment_method": "Sandbox Online Payment (Test Gateway)",
        },
        follow_redirects=False,
    )
    assert co_mock.status_code == 200  # rejected with flash without creating order

    # Razorpay UPI checkout succeeds against DynamoDB backend
    co_rzp = client.post(
        "/checkout",
        data={
            "customer_name": "Render Cloud Buyer",
            "customer_phone": "+91 9811122233",
            "delivery_address": "100 Cyber Hub, Gurugram",
            "payment_method": "UPI (Razorpay)",
        },
        follow_redirects=False,
    )
    assert co_rzp.status_code == 302
    assert "/payments/razorpay/" in co_rzp.headers["Location"]
    pay_id = co_rzp.headers["Location"].rsplit("/", 1)[-1]
    pay = repos.payments.get_payment_by_id(pay_id)
    assert pay["currency"] == "INR"

    verify = client.post(
        f"/payments/razorpay/{pay_id}/verify",
        json={
            "razorpay_order_id": pay["gateway_order_id"],
            "razorpay_payment_id": "pay_render_ddb_1",
            "razorpay_signature": _rzp_sig(pay["gateway_order_id"], "pay_render_ddb_1", key_secret),
        },
    )
    assert verify.status_code == 200
    assert verify.get_json()["status"] == "Paid"
    assert client.get(f"/orders/{pay['order_id']}/receipt.pdf").status_code == 200


def test_render_bootstrap_script_initializes_local_sqlite_idempotently(tmp_path, monkeypatch):
    import scripts.render_bootstrap as rb

    class LocalBootConfig(TestingConfig):
        LOCAL_DB_PATH = str(tmp_path / "boot_local.db")
        STORAGE_BACKEND = "local"
        AUTO_CREATE_TABLES = False

    monkeypatch.setenv("ADMIN_EMAIL", "boot.admin@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "BootAdmin123!")

    boot_app = create_app(LocalBootConfig)
    monkeypatch.setattr(rb, "create_app", lambda: boot_app)
    assert rb.main() == 0
    repos = boot_app.extensions["repos"]
    assert len(repos.restaurants.list_restaurants()) == 12
    assert repos.users.get_user_by_email("boot.admin@example.com") is not None
    # Second run stays cleanly idempotent
    assert rb.main() == 0
    assert len(repos.restaurants.list_restaurants()) == 12


def test_render_bootstrap_script_provisions_and_seeds_dynamodb_idempotently(tmp_path, monkeypatch):
    import scripts.render_bootstrap as rb

    fake_res = _FakeDynamoResource(page_size=25)
    # First health check fails (tables not yet created), then succeeds after ensure_dynamodb_tables
    fake_client = _CountingDynamoClient(fail=True)

    class DdbBootConfig(TestingConfig):
        STORAGE_BACKEND = "dynamodb"
        AUTO_CREATE_TABLES = True
        AWS_REGION = "us-east-1"
        LOCAL_DB_PATH = str(tmp_path / "unused.db")

    monkeypatch.setenv("ADMIN_EMAIL", "ddb.admin@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "DdbAdmin123!")

    with patch("app.build_repositories", side_effect=lambda cfg: create_dynamodb_repositories(cfg, resource=fake_res, client=fake_client)):
        ddb_app = create_app(DdbBootConfig)

    monkeypatch.setattr(rb, "create_app", lambda: ddb_app)
    monkeypatch.setattr(rb, "create_dynamodb_client", lambda cfg: fake_client)
    monkeypatch.setattr(rb, "ensure_dynamodb_tables", lambda c, cfg, wait_for_active=True: {"created": ["Users", "Restaurants"], "skipped": []})

    assert rb.main() == 0
    repos = ddb_app.extensions["repos"]
    assert len(repos.restaurants.list_restaurants()) == 12
    assert repos.coupons.get_coupon_by_code("SAVE10") is not None
    assert repos.users.get_user_by_email("ddb.admin@example.com") is not None

    # Subsequent boot when tables are ACTIVE skips ensure_dynamodb_tables and preserves state
    fake_client.fail = False
    monkeypatch.setattr(rb, "ensure_dynamodb_tables", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Should skip create_table when tables are ACTIVE")))
    assert rb.main() == 0
    assert len(repos.restaurants.list_restaurants()) == 12
