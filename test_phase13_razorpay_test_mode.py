"""Phase 13 tests: Razorpay Test Mode conflict fixes, INR support, pending/cancelled/failed states, replay guards, COD, and HMAC sandbox preservation."""

from __future__ import annotations

import hashlib
import hmac
import re
from types import SimpleNamespace

import pytest
import razorpay
from werkzeug.security import generate_password_hash

from app import create_app
from app.config import Config, TestingConfig
from app.services.order_service import OrderError, get_available_payment_methods, place_order
from app.services.payment_service import (
    PaymentError,
    compute_gateway_signature,
    is_razorpay_configured,
    is_sandbox_payment_enabled,
    verify_and_complete_sandbox_payment,
)
from scripts.seed_data import seed_sample_catalog


def _rzp_sig(order_id: str, payment_id: str, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


class _ConfigurableRazorpayMock:
    """Mock official Razorpay client supporting custom fetch statuses & currencies for tests."""

    def __init__(self, key_id: str, key_secret: str, *, currency: str = "INR"):
        self.real_sdk = razorpay.Client(auth=(key_id, key_secret))
        self.key_secret = key_secret
        self.currency = currency
        self.fetch_status = "captured"
        self.fetch_currency = currency
        self.fetch_amount_override: int | None = None
        self.created_orders: list[dict] = []
        self._last_order_id = ""
        self._last_amount = 0
        self.utility = self.real_sdk.utility
        self.order = SimpleNamespace(create=self._create_order)
        self.payment = SimpleNamespace(
            fetch=self._fetch_payment,
            capture=self._capture_payment,
            refund=lambda pid, data: {"id": "rfnd_mock_1", "payment_id": pid, "amount": data["amount"]},
        )

    def _create_order(self, data: dict) -> dict:
        self._last_amount = int(data["amount"])
        self._last_order_id = f"order_rzp_inr_{len(self.created_orders) + 1}"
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
        order_ref = self._last_order_id
        return {
            "id": payment_id,
            "order_id": order_ref,
            "amount": (
                self.fetch_amount_override if self.fetch_amount_override is not None else self._last_amount
            ),
            "currency": self.fetch_currency,
            "status": self.fetch_status,
        }

    def _capture_payment(self, payment_id: str, amount: int) -> dict:
        return {"id": payment_id, "order_id": self._last_order_id, "amount": amount, "status": "captured"}


def _make_rzp_app(tmp_path, mock_client=None, *, key_id="rzp_test_InrKey001", key_secret="rzp_test_SecretKey001"):
    class RzpInrConfig(TestingConfig):
        LOCAL_DB_PATH = str(tmp_path / "p13_rzp.db")
        RAZORPAY_ENABLED = True
        RAZORPAY_MODE = "test"
        RAZORPAY_ALLOW_LIVE = False
        RAZORPAY_KEY_ID = key_id
        RAZORPAY_KEY_SECRET = key_secret
        RAZORPAY_CURRENCY = "INR"

    app = create_app(RzpInrConfig)
    if mock_client is None:
        mock_client = _ConfigurableRazorpayMock(key_id, key_secret, currency="INR")
    app.extensions["razorpay_client_factory"] = lambda kid, sec: mock_client
    return app, mock_client, key_id, key_secret


def _register_and_add_dish(client, repos, email="inr.buyer@example.com"):
    seed_sample_catalog(repos)
    pizza = next(i for i in repos.food_items.list_food_items() if i["name"] == "Margherita Classica")
    client.post(
        "/auth/register",
        data={
            "full_name": "Ananya Rao",
            "email": email,
            "phone": "+91 9876543210",
            "address": "42 MG Road, Bengaluru",
            "password": "StrongPass123!",
            "confirm_password": "StrongPass123!",
        },
    )
    client.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 1})
    return pizza


def test_config_keeps_razorpay_gated_by_default_and_blocks_mock_in_production(tmp_path):
    assert Config.RAZORPAY_CURRENCY == "INR"
    assert TestingConfig.RAZORPAY_ENABLED is False
    assert is_razorpay_configured(TestingConfig.__dict__) is False

    prod_cfg = {
        "FLASK_ENV": "production",
        "RAZORPAY_ENABLED": True,
        "RAZORPAY_MODE": "live",
        "RAZORPAY_ALLOW_LIVE": True,
        "RAZORPAY_KEY_ID": "rzp_live_ProdKey123",
        "RAZORPAY_KEY_SECRET": "prod_secret_123",
        "TAX_RATE": 0.05,
        "DELIVERY_FEE": 2.99,
        "FREE_DELIVERY_THRESHOLD": 35.0,
    }
    assert is_sandbox_payment_enabled(prod_cfg) is False
    methods = get_available_payment_methods(prod_cfg)
    assert "Sandbox Online Payment (Test Gateway)" not in methods
    assert "Cash on Delivery" in methods
    assert "UPI (Razorpay)" in methods

    # Direct production sandbox verification attempt must be refused
    app, _, _, _ = _make_rzp_app(tmp_path)
    repos = app.extensions["repos"]
    with pytest.raises(PaymentError, match="disabled in production"):
        verify_and_complete_sandbox_payment(
            repos,
            prod_cfg,
            payment_id="any",
            reported_amount="10.00",
            outcome="success",
            gateway_signature="abc",
            gateway_tx_ref="SBX-1",
        )


def test_razorpay_upi_card_netbanking_checkout_inr_verify_and_receipts(tmp_path):
    app, mock_client, key_id, key_secret = _make_rzp_app(tmp_path)
    repos = app.extensions["repos"]
    client = app.test_client()
    dish = _register_and_add_dish(client, repos)

    for method_name, expected_pref in (
        ("UPI (Razorpay)", "upi"),
        ("Debit / Credit Card (Razorpay)", "card"),
        ("Net Banking (Razorpay)", "netbanking"),
    ):
        client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 1})
        co = client.post(
            "/checkout",
            data={
                "customer_name": "Ananya Rao",
                "customer_phone": "+91 9876543210",
                "delivery_address": "42 MG Road, Bengaluru",
                "payment_method": method_name,
            },
            follow_redirects=False,
        )
        assert co.status_code == 302
        pay_url = co.headers["Location"]
        assert "/payments/razorpay/" in pay_url
        payment_id = pay_url.rsplit("/", 1)[-1]

        page = client.get(pay_url)
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert f'const preferred = "{expected_pref}"' in html
        assert "RAZORPAY TEST MODE" in html
        assert "INR" in html
        assert key_id in html
        assert key_secret not in html

    # Verify the last payment (Net Banking) with forged signature -> fails 400
    customer = repos.users.list_users(role="customer")[0]
    last_pay = repos.payments.list_payments_by_user(customer["user_id"])[0]
    rzp_order_id = last_pay["gateway_order_id"]
    bad_sig = client.post(
        f"/payments/razorpay/{last_pay['payment_id']}/verify",
        json={
            "razorpay_order_id": rzp_order_id,
            "razorpay_payment_id": "pay_tamper_01",
            "razorpay_signature": "invalid-signature",
        },
    )
    assert bad_sig.status_code == 400
    assert repos.orders.get_order_by_id(last_pay["order_id"])["payment_status"] == "Initiated"

    # Mismatched currency in Razorpay backend fetch -> blocked cleanly
    mock_client.fetch_currency = "USD"
    bad_curr = client.post(
        f"/payments/razorpay/{last_pay['payment_id']}/verify",
        json={
            "razorpay_order_id": rzp_order_id,
            "razorpay_payment_id": "pay_curr_mismatch",
            "razorpay_signature": _rzp_sig(rzp_order_id, "pay_curr_mismatch", key_secret),
        },
    )
    assert bad_curr.status_code == 400
    mock_client.fetch_currency = "INR"

    # Complete valid payment
    ok = client.post(
        f"/payments/razorpay/{last_pay['payment_id']}/verify",
        json={
            "razorpay_order_id": rzp_order_id,
            "razorpay_payment_id": "pay_inr_verified_1",
            "razorpay_signature": _rzp_sig(rzp_order_id, "pay_inr_verified_1", key_secret),
        },
    )
    assert ok.status_code == 200
    assert ok.get_json()["status"] == "Paid"
    assert ok.get_json()["duplicate"] is False

    # Check HTML receipt, PDF receipt, and Order History payment status
    order_id = last_pay["order_id"]
    hist_html = client.get("/orders").get_data(as_text=True)
    assert "Pay: Paid" in hist_html
    assert f"/orders/{order_id}/receipt" in hist_html

    rcp_html = client.get(f"/orders/{order_id}/receipt").get_data(as_text=True)
    assert "Razorpay (TEST" in rcp_html
    assert "INR" in rcp_html
    assert "pay_inr_verified_1" in rcp_html

    pdf = client.get(f"/orders/{order_id}/receipt.pdf")
    assert pdf.status_code == 200
    assert pdf.data.startswith(b"%PDF-1.4")


def test_razorpay_pending_reconcile_cancelled_replay_and_cross_attempt_duplicate_guards(tmp_path):
    app, mock_client, _, key_secret = _make_rzp_app(tmp_path)
    repos = app.extensions["repos"]
    client = app.test_client()
    _register_and_add_dish(client, repos, email="edge.buyer@example.com")

    # 1. Async Pending Razorpay attempt ('created') -> stays Pending, blocks receipt, then reconciles to Paid
    co1 = client.post(
        "/checkout",
        data={
            "customer_name": "Ananya Rao",
            "customer_phone": "+91 9876543210",
            "delivery_address": "42 MG Road, Bengaluru",
            "payment_method": "UPI (Razorpay)",
        },
        follow_redirects=False,
    )
    pay1_id = co1.headers["Location"].rsplit("/", 1)[-1]
    pay1 = repos.payments.get_payment_by_id(pay1_id)
    order1_id = pay1["order_id"]

    mock_client.fetch_status = "created"
    pending_res = client.post(
        f"/payments/razorpay/{pay1_id}/verify",
        json={
            "razorpay_order_id": pay1["gateway_order_id"],
            "razorpay_payment_id": "pay_async_pending_1",
            "razorpay_signature": _rzp_sig(pay1["gateway_order_id"], "pay_async_pending_1", key_secret),
        },
    )
    assert pending_res.status_code == 200
    assert pending_res.get_json()["status"] == "Pending"
    assert repos.orders.get_order_by_id(order1_id)["status"] == "Pending Payment"
    assert repos.orders.get_order_by_id(order1_id)["payment_status"] == "Pending"

    # Non-COD Pending Razorpay order MUST NOT issue receipts or show Pay: Paid
    assert client.get(f"/orders/{order1_id}/receipt.pdf").status_code == 400
    hist_pending = client.get("/orders").get_data(as_text=True)
    assert "Pay: Pending" in hist_pending
    assert f'/orders/{order1_id}/receipt.pdf"' not in hist_pending

    # Tracking page offers Check Payment Status while pending
    track_pending = client.get(f"/orders/{order1_id}").get_data(as_text=True)
    assert "Check Payment Status" in track_pending
    assert "Awaiting Confirmation" in track_pending

    # Gateway captures async -> status-check reconciles order to Placed & Paid
    mock_client.fetch_status = "captured"
    rec = client.post(f"/payments/razorpay/{pay1_id}/status-check", json={})
    assert rec.status_code == 200
    assert rec.get_json()["status"] == "Paid"
    assert repos.orders.get_order_by_id(order1_id)["status"] == "Placed"
    assert repos.orders.get_order_by_id(order1_id)["payment_status"] == "Paid"
    assert client.get(f"/orders/{order1_id}/receipt.pdf").status_code == 200

    # 2. Retry supersedes older Initiated attempt -> old payment cannot settle after new retry
    dish = repos.food_items.list_food_items()[0]
    client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 1})
    co2 = client.post(
        "/checkout",
        data={
            "customer_name": "Ananya Rao",
            "customer_phone": "+91 9876543210",
            "delivery_address": "42 MG Road, Bengaluru",
            "payment_method": "Debit / Credit Card (Razorpay)",
        },
        follow_redirects=False,
    )
    old_pay_id = co2.headers["Location"].rsplit("/", 1)[-1]
    old_pay = repos.payments.get_payment_by_id(old_pay_id)
    order2_id = old_pay["order_id"]

    # Customer cancels checkout modal on page -> marks payment Cancelled while allowing retry
    cancel_modal = client.post(
        f"/payments/razorpay/{old_pay_id}/failed",
        json={
            "razorpay_order_id": old_pay["gateway_order_id"],
            "error_code": "USER_CANCELLED",
            "cancelled": True,
            "error_description": "Closed Razorpay window",
        },
    )
    assert cancel_modal.status_code == 200
    assert cancel_modal.get_json()["status"] == "Cancelled"
    assert repos.orders.get_order_by_id(order2_id)["payment_status"] == "Cancelled"
    assert "Pay / Retry" in client.get("/orders").get_data(as_text=True)

    # Customer retries payment -> old_pay superseded/cancelled, new_pay becomes active
    retry = client.post(f"/orders/{order2_id}/retry-payment", follow_redirects=False)
    assert retry.status_code == 302
    assert "/payments/razorpay/" in retry.headers["Location"]
    new_pay_id = retry.headers["Location"].rsplit("/", 1)[-1]
    new_pay = repos.payments.get_payment_by_id(new_pay_id)
    assert new_pay is not None
    assert new_pay_id != old_pay_id

    # Stale callback on cancelled old_pay must fail 400
    stale_old = client.post(
        f"/payments/razorpay/{old_pay_id}/verify",
        json={
            "razorpay_order_id": old_pay["gateway_order_id"],
            "razorpay_payment_id": "pay_stale_old",
            "razorpay_signature": _rzp_sig(old_pay["gateway_order_id"], "pay_stale_old", key_secret),
        },
    )
    assert stale_old.status_code == 400

    # Complete new_pay -> succeeds
    ok2 = client.post(
        f"/payments/razorpay/{new_pay_id}/verify",
        json={
            "razorpay_order_id": new_pay["gateway_order_id"],
            "razorpay_payment_id": "pay_retry_ok_2",
            "razorpay_signature": _rzp_sig(new_pay["gateway_order_id"], "pay_retry_ok_2", key_secret),
        },
    )
    assert ok2.status_code == 200
    assert repos.orders.get_order_by_id(order2_id)["payment_status"] == "Paid"

    # Cross-attempt duplicate guard: retrying or settling even an unpaid attempt on Paid order fails
    paid_retry = client.post(f"/orders/{order2_id}/retry-payment", follow_redirects=False)
    assert paid_retry.status_code == 302
    assert f"/orders/{order2_id}" in paid_retry.headers["Location"]

    # 3. Cancelled order cannot be paid by stale Razorpay callback afterwards
    client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 1})
    co3 = client.post(
        "/checkout",
        data={
            "customer_name": "Ananya Rao",
            "customer_phone": "+91 9876543210",
            "delivery_address": "42 MG Road, Bengaluru",
            "payment_method": "UPI (Razorpay)",
        },
        follow_redirects=False,
    )
    p3_id = co3.headers["Location"].rsplit("/", 1)[-1]
    p3 = repos.payments.get_payment_by_id(p3_id)
    o3_id = p3["order_id"]

    cancel_ord = client.post(f"/orders/{o3_id}/cancel", follow_redirects=False)
    assert cancel_ord.status_code == 302
    assert repos.orders.get_order_by_id(o3_id)["status"] == "Cancelled"
    assert repos.orders.get_order_by_id(o3_id)["payment_status"] == "Cancelled"

    replay_cancelled = client.post(
        f"/payments/razorpay/{p3_id}/verify",
        json={
            "razorpay_order_id": p3["gateway_order_id"],
            "razorpay_payment_id": "pay_after_cancel",
            "razorpay_signature": _rzp_sig(p3["gateway_order_id"], "pay_after_cancel", key_secret),
        },
    )
    assert replay_cancelled.status_code == 400
    assert repos.orders.get_order_by_id(o3_id)["status"] == "Cancelled"


def test_cod_and_hmac_sandbox_preserved_alongside_razorpay(tmp_path):
    app, _, _, _ = _make_rzp_app(tmp_path)
    repos = app.extensions["repos"]
    client = app.test_client()
    dish = _register_and_add_dish(client, repos, email="coexist@example.com")

    # Separate COD order
    co_cod = client.post(
        "/checkout",
        data={
            "customer_name": "Ananya Rao",
            "customer_phone": "+91 9876543210",
            "delivery_address": "42 MG Road, Bengaluru",
            "payment_method": "Cash on Delivery",
        },
        follow_redirects=False,
    )
    assert co_cod.status_code == 302
    cod_order_id = co_cod.headers["Location"].rsplit("/", 1)[-1]
    assert repos.orders.get_order_by_id(cod_order_id)["payment_status"] == "Pending"
    assert client.get(f"/orders/{cod_order_id}/receipt.pdf").status_code == 200

    # Separate HMAC Sandbox order
    client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 1})
    co_sbx = client.post(
        "/checkout",
        data={
            "customer_name": "Ananya Rao",
            "customer_phone": "+91 9876543210",
            "delivery_address": "42 MG Road, Bengaluru",
            "payment_method": "Sandbox Online Payment (Test Gateway)",
        },
        follow_redirects=False,
    )
    assert "/payments/sandbox/" in co_sbx.headers["Location"]
    sbx_pid = co_sbx.headers["Location"].rsplit("/", 1)[-1]
    sbx_pay = repos.payments.get_payment_by_id(sbx_pid)
    sig = compute_gateway_signature(
        app.config,
        payment_id=sbx_pid,
        order_id=sbx_pay["order_id"],
        amount=float(sbx_pay["amount"]),
        nonce=sbx_pay["gateway_nonce"],
        outcome="success",
    )
    verify_sbx = client.post(
        f"/payments/sandbox/{sbx_pid}/verify",
        data={
            "outcome": "success",
            "reported_amount": str(sbx_pay["amount"]),
            "gateway_signature": sig,
            "gateway_tx_ref": "SBX-COEXIST01",
        },
        follow_redirects=False,
    )
    assert verify_sbx.status_code == 302
    assert repos.orders.get_order_by_id(sbx_pay["order_id"])["payment_status"] == "Paid"
    assert client.get(f"/orders/{sbx_pay['order_id']}/receipt.pdf").status_code == 200
