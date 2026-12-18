"""Regression & verification tests for persistent secrets, role-based sidebar, COD receipts, and reload-free checkout."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.config import (
    TestingConfig,
    _resolve_payment_signing_secret,
    _resolve_persisted_secret,
)
from app.services.order_service import get_available_payment_methods
from app.services.payment_service import compute_gateway_signature
from scripts.seed_data import seed_sample_catalog


def _extract_sidebar_html(html: str) -> str:
    match = re.search(r'<aside[^>]+id="savorya-left-sidebar"[^>]*>.*?</aside>', html, re.S)
    assert match is not None, "Expected desktop left sidebar in rendered HTML"
    return match.group(0)


def _extract_mobile_sidebar_html(html: str) -> str:
    match = re.search(r'<div[^>]+id="savoryaMobileSidebar"[^>]*>.*?</div>\s*</div>', html, re.S)
    assert match is not None, "Expected mobile offcanvas sidebar in rendered HTML"
    return match.group(0)


def _extract_checkout_token(html: str) -> str:
    match = re.search(r'name="checkout_token"\s+value="([^"]+)"', html)
    assert match is not None, "Expected hidden checkout_token on /checkout page"
    return match.group(1)


def test_persisted_secret_helpers_survive_restarts_and_guard_production(tmp_path: Path, monkeypatch):
    secret_file = tmp_path / "instance" / ".local_secrets.json"
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("PAYMENT_SIGNING_SECRET", raising=False)
    monkeypatch.setenv("FLASK_ENV", "development")

    first_app_secret = _resolve_persisted_secret("SECRET_KEY", storage_file=secret_file)
    first_pay_secret = _resolve_persisted_secret("PAYMENT_SIGNING_SECRET", storage_file=secret_file)
    assert len(first_app_secret) == 64
    assert len(first_pay_secret) == 64
    assert first_app_secret != first_pay_secret

    # Second resolution (simulating server restart) must return exact same persisted values
    second_app_secret = _resolve_persisted_secret("SECRET_KEY", storage_file=secret_file)
    second_pay_secret = _resolve_persisted_secret("PAYMENT_SIGNING_SECRET", storage_file=secret_file)
    assert second_app_secret == first_app_secret
    assert second_pay_secret == first_pay_secret

    # Production mode must reject missing or placeholder PAYMENT_SIGNING_SECRET
    monkeypatch.setenv("FLASK_ENV", "production")
    monkeypatch.setenv("PAYMENT_SIGNING_SECRET", "replace-with-payment-hmac-signing-secret")
    with pytest.raises(RuntimeError):
        _resolve_payment_signing_secret()

    monkeypatch.setenv("PAYMENT_SIGNING_SECRET", "prod-verified-signing-secret-abcdef123456")
    assert _resolve_payment_signing_secret() == "prod-verified-signing-secret-abcdef123456"


def test_session_cookie_and_sandbox_hmac_remain_valid_across_app_restarts(tmp_path: Path):
    db_path = tmp_path / "restart_check.db"
    secret_file = tmp_path / "instance" / ".local_secrets.json"
    persisted_app_secret = _resolve_persisted_secret("SECRET_KEY", storage_file=secret_file)
    persisted_pay_secret = _resolve_persisted_secret("PAYMENT_SIGNING_SECRET", storage_file=secret_file)

    class RestartableConfig(TestingConfig):
        LOCAL_DB_PATH = str(db_path)
        SECRET_KEY = persisted_app_secret
        PAYMENT_SIGNING_SECRET = persisted_pay_secret

    app_boot_1 = create_app(RestartableConfig)
    repos1 = app_boot_1.extensions["repos"]
    seed_sample_catalog(repos1)
    pizza = next(i for i in repos1.food_items.list_food_items() if i["name"] == "Margherita Classica")

    client1 = app_boot_1.test_client()
    client1.post(
        "/auth/register",
        data={
            "full_name": "Restart Tester",
            "email": "restart@example.com",
            "phone": "+1 555-7700",
            "address": "101 Persistence Way",
            "password": "StrongPass123!",
            "confirm_password": "StrongPass123!",
        },
    )
    client1.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 1})
    checkout_html = client1.get("/checkout").get_data(as_text=True)
    token = _extract_checkout_token(checkout_html)
    sandbox_method = next(
        m for m in get_available_payment_methods(app_boot_1.config) if m != "Cash on Delivery"
    )
    checkout_resp = client1.post(
        "/checkout",
        data={
            "checkout_token": token,
            "customer_name": "Restart Tester",
            "customer_phone": "+1 555-7700",
            "delivery_address": "101 Persistence Way",
            "payment_method": sandbox_method,
            "notes": "Verify HMAC across restart",
        },
        follow_redirects=False,
    )
    assert checkout_resp.status_code == 302
    gateway_url = checkout_resp.headers["Location"]
    payment_id = gateway_url.rstrip("/").split("/")[-1]

    gateway_html = client1.get(gateway_url).get_data(as_text=True)
    sig_match = re.search(r'name="gateway_signature"\s+value="([^"]+)"', gateway_html)
    amt_match = re.search(r'name="reported_amount"\s+value="([^"]+)"', gateway_html)
    assert sig_match is not None and amt_match is not None
    sig = sig_match.group(1)
    reported_amount = amt_match.group(1)

    # Extract session cookie value held by client1 before boot 1 terminates
    session_cookie = client1.get_cookie("session")
    assert session_cookie is not None

    # Simulate fresh application boot using the same DB and persisted secrets
    class RestartedBootConfig(TestingConfig):
        LOCAL_DB_PATH = str(db_path)
        SECRET_KEY = _resolve_persisted_secret("SECRET_KEY", storage_file=secret_file)
        PAYMENT_SIGNING_SECRET = _resolve_persisted_secret(
            "PAYMENT_SIGNING_SECRET", storage_file=secret_file
        )

    app_boot_2 = create_app(RestartedBootConfig)
    client2 = app_boot_2.test_client()
    client2.set_cookie("session", session_cookie.value)

    profile_resp = client2.get("/auth/profile", follow_redirects=False)
    assert profile_resp.status_code == 200
    assert b"Restart Tester" in profile_resp.data

    verify_resp = client2.post(
        f"/payments/sandbox/{payment_id}/verify",
        data={
            "outcome": "success",
            "reported_amount": reported_amount,
            "gateway_signature": sig,
            "gateway_tx_ref": "SBX-RESTART01",
        },
        follow_redirects=False,
    )
    assert verify_resp.status_code == 302
    order = app_boot_2.extensions["repos"].orders.list_all_orders()[0]
    assert order["payment_status"] == "Paid"
    expected_sig = compute_gateway_signature(
        app_boot_2.config,
        payment_id=payment_id,
        order_id=order["order_id"],
        amount=float(reported_amount),
        nonce=app_boot_2.extensions["repos"].payments.get_payment_by_id(payment_id)["gateway_nonce"],
        outcome="success",
    )
    assert sig == expected_sig


def test_role_based_sidebar_navigation_and_rbac_guards(client, repos):
    seed_sample_catalog(repos)
    repos.users.create_user(
        {
            "email": "admin.role@example.com",
            "full_name": "Ops Admin",
            "phone": "+1 555-9000",
            "address": "HQ Suite 1",
            "password_hash": generate_password_hash("AdminPass123!"),
            "role": "admin",
        }
    )
    repos.users.create_user(
        {
            "email": "staff.role@example.com",
            "full_name": "Kitchen Staff",
            "phone": "+1 555-9001",
            "address": "Kitchen Bay 2",
            "password_hash": generate_password_hash("StaffPass123!"),
            "role": "employee",
            "employee_code": "EMP-701",
            "assigned_role": "Dispatcher",
        }
    )

    # 1. Guest & Customer see customer sidebar navigation
    guest_html = client.get("/").get_data(as_text=True)
    guest_sidebar = _extract_sidebar_html(guest_html)
    assert 'href="/orders"' in guest_sidebar
    assert 'href="/orders/live"' in guest_sidebar
    assert 'href="/cart"' in guest_sidebar
    assert 'href="/auth/profile"' in guest_sidebar

    client.post(
        "/auth/register",
        data={
            "full_name": "Regular Customer",
            "email": "cust.role@example.com",
            "phone": "+1 555-9002",
            "address": "500 Oak Blvd",
            "password": "CustomerPass123!",
            "confirm_password": "CustomerPass123!",
        },
    )
    cust_html = client.get("/").get_data(as_text=True)
    cust_sidebar = _extract_sidebar_html(cust_html)
    assert "My Orders" in cust_sidebar
    assert 'href="/orders"' in cust_sidebar
    assert 'href="/orders/live"' in cust_sidebar
    assert 'href="/admin/"' not in cust_sidebar
    assert 'href="/employee/"' not in cust_sidebar
    client.post("/auth/logout")

    # 2. Admin sees admin navigation on / with zero customer-only 403 links
    admin_login = client.post(
        "/admin/login",
        data={"email": "admin.role@example.com", "password": "AdminPass123!"},
        follow_redirects=False,
    )
    assert admin_login.status_code == 302
    admin_home_html = client.get("/").get_data(as_text=True)
    admin_sidebar = _extract_sidebar_html(admin_home_html)
    admin_mobile = _extract_mobile_sidebar_html(admin_home_html)
    for html_part in (admin_sidebar, admin_mobile):
        assert 'href="/admin/"' in html_part
        assert 'href="/admin/orders"' in html_part
        assert 'href="/admin/payments"' in html_part
        assert 'href="/admin/menu"' in html_part
        assert 'href="/admin/audit-logs"' in html_part
        assert 'href="/orders"' not in html_part
        assert 'href="/orders/live"' not in html_part
        assert 'href="/cart"' not in html_part
        assert 'href="/auth/profile"' not in html_part

    # Backend customer-only & employee-only protections remain strict for Admin
    assert client.get("/orders").status_code == 403
    assert client.get("/orders/live").status_code == 403
    assert client.get("/checkout").status_code == 403
    assert client.get("/employee/").status_code == 403
    assert client.get("/admin/").status_code == 200
    client.post("/auth/logout")

    # 3. Employee sees employee navigation on / with zero customer-only or admin-only links
    emp_login = client.post(
        "/employee/login",
        data={"email": "staff.role@example.com", "password": "StaffPass123!"},
        follow_redirects=False,
    )
    assert emp_login.status_code == 302
    emp_home_html = client.get("/").get_data(as_text=True)
    emp_sidebar = _extract_sidebar_html(emp_home_html)
    emp_mobile = _extract_mobile_sidebar_html(emp_home_html)
    for html_part in (emp_sidebar, emp_mobile):
        assert 'href="/employee/"' in html_part
        assert 'href="/employee/orders"' in html_part
        assert 'href="/employee/menu"' in html_part
        assert 'href="/employee/profile"' in html_part
        assert 'href="/orders"' not in html_part
        assert 'href="/orders/live"' not in html_part
        assert 'href="/cart"' not in html_part
        assert 'href="/auth/profile"' not in html_part
        assert 'href="/admin/"' not in html_part

    assert client.get("/orders").status_code == 403
    assert client.get("/orders/live").status_code == 403
    assert client.get("/checkout").status_code == 403
    assert client.get("/admin/").status_code == 403
    assert client.get("/employee/").status_code == 200


def test_pending_cod_order_history_shows_receipt_actions_without_marking_paid(client, repos):
    seed_sample_catalog(repos)
    pizza = next(i for i in repos.food_items.list_food_items() if i["name"] == "Margherita Classica")

    client.post(
        "/auth/register",
        data={
            "full_name": "COD Customer",
            "email": "cod.customer@example.com",
            "phone": "+1 555-2211",
            "address": "22 Elm Street, Suite 4",
            "password": "CustomerPass123!",
            "confirm_password": "CustomerPass123!",
        },
    )
    client.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 1})
    checkout_html = client.get("/checkout").get_data(as_text=True)
    token = _extract_checkout_token(checkout_html)

    resp = client.post(
        "/checkout",
        data={
            "checkout_token": token,
            "customer_name": "COD Customer",
            "customer_phone": "+1 555-2211",
            "delivery_address": "22 Elm Street, Suite 4",
            "payment_method": "Cash on Delivery",
            "notes": "Call at gate",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    orders = repos.orders.list_all_orders()
    assert len(orders) == 1
    order = orders[0]
    order_id = order["order_id"]
    assert order["payment_method"] == "Cash on Delivery"
    assert order["payment_status"] == "Pending"

    history_html = client.get("/orders").get_data(as_text=True)
    assert "Pay: Pending" in history_html
    assert "Pay: Paid" not in history_html
    assert f'/orders/{order_id}/receipt"' in history_html
    assert f'/orders/{order_id}/receipt.pdf"' in history_html

    receipt_html = client.get(f"/orders/{order_id}/receipt")
    assert receipt_html.status_code == 200
    assert b"Cash on Delivery" in receipt_html.data
    assert b"Pending" in receipt_html.data

    receipt_pdf = client.get(f"/orders/{order_id}/receipt.pdf")
    assert receipt_pdf.status_code == 200
    assert receipt_pdf.mimetype == "application/pdf"
    assert receipt_pdf.data.startswith(b"%PDF-")

    # Payment status in DB must remain Pending
    stored = repos.orders.get_order_by_id(order_id)
    assert stored is not None
    assert stored["payment_status"] == "Pending"


def test_checkout_avoids_full_reload_and_updates_address_cart_coupon_preserving_notes(client, repos):
    seed_sample_catalog(repos)
    pizza = next(i for i in repos.food_items.list_food_items() if i["name"] == "Margherita Classica")

    client.post(
        "/auth/register",
        data={
            "full_name": "Checkout Flow User",
            "email": "checkout.flow@example.com",
            "phone": "+1 555-3344",
            "address": "10 Initial Road",
            "password": "CustomerPass123!",
            "confirm_password": "CustomerPass123!",
        },
    )
    client.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 1})

    checkout_page = client.get("/checkout")
    assert checkout_page.status_code == 200
    checkout_html = checkout_page.get_data(as_text=True)
    assert "window.location.reload" not in checkout_html
    assert "renderCheckoutCartSummary" in checkout_html
    assert "renderSavedAddresses" in checkout_html
    token = _extract_checkout_token(checkout_html)

    # Inline add + edit address JSON APIs
    add_addr = client.post(
        "/auth/addresses/add",
        json={"label": "Office", "address": "500 Tech Park Blvd", "make_default": True},
        headers={"Accept": "application/json"},
    )
    assert add_addr.status_code == 200
    addrs = add_addr.get_json()["saved_addresses"]
    office = next(a for a in addrs if a["label"] == "Office")

    edit_addr = client.post(
        f"/auth/addresses/{office['address_id']}/edit",
        json={"label": "HQ Office", "address": "550 Tech Park Blvd, Floor 4", "make_default": True},
        headers={"Accept": "application/json"},
    )
    assert edit_addr.status_code == 200
    assert any(a["label"] == "HQ Office" for a in edit_addr.get_json()["saved_addresses"])

    # Inline cart qty update -> >= $20 -> SAVE10 coupon apply -> checkout placement with notes preserved
    qty_resp = client.post("/api/cart/update", json={"item_id": pizza["item_id"], "quantity": 2})
    assert qty_resp.status_code == 200
    assert qty_resp.get_json()["cart"]["item_count"] == 2

    coupon_resp = client.post("/api/cart/coupon", json={"coupon_code": "SAVE10"})
    assert coupon_resp.status_code == 200
    coupon_cart = coupon_resp.get_json()["cart"]
    assert coupon_cart["coupon_code"] == "SAVE10"
    assert coupon_cart["discount_amount"] > 0

    place_resp = client.post(
        "/checkout",
        data={
            "checkout_token": token,
            "customer_name": "Checkout Flow User",
            "customer_phone": "+1 555-3344",
            "delivery_address": "550 Tech Park Blvd, Floor 4",
            "payment_method": "Cash on Delivery",
            "notes": "Leave with reception desk",
        },
        follow_redirects=False,
    )
    assert place_resp.status_code == 302
    placed_order = repos.orders.list_all_orders()[0]
    assert placed_order["delivery_address"] == "550 Tech Park Blvd, Floor 4"
    assert placed_order["notes"] == "Leave with reception desk"
    assert placed_order["coupon_code"] == "SAVE10"
    assert placed_order["discount_amount"] == coupon_cart["discount_amount"]
