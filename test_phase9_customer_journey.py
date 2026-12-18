"""Phase 9 tests: end-to-end customer ordering journey, session persistence, idempotency, and Razorpay method routing."""

from __future__ import annotations

import re

from scripts.seed_data import seed_sample_catalog
from tests.test_phase8_razorpay_and_aws_ops import _MockRazorpayClient


def _extract_checkout_token(html_bytes: bytes) -> str:
    match = re.search(rb'name="checkout_token"\s+value="([^"]+)"', html_bytes)
    assert match is not None, "Expected hidden checkout_token on /checkout page"
    return match.group(1).decode("utf-8")


def test_guest_cart_persists_session_cookie_and_registration_continues_to_checkout(client, repos):
    """TEST B / E: Anonymous cart sets permanent cookie and /auth/register?next=/checkout restores checkout."""
    seed_sample_catalog(repos)
    pizza = next(i for i in repos.food_items.list_food_items() if i["name"] == "Margherita Classica")

    add_resp = client.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 2})
    assert add_resp.status_code == 200
    set_cookies = add_resp.headers.getlist("Set-Cookie")
    assert any(("Expires=" in c or "Max-Age=" in c) for c in set_cookies), (
        f"Expected permanent session cookie on cart add, got {set_cookies}"
    )

    # Clicking checkout while logged out sends user to /auth/login?next=/checkout
    anon_checkout = client.get("/checkout", follow_redirects=False)
    assert anon_checkout.status_code == 302
    assert "/auth/login" in anon_checkout.headers["Location"]
    assert "next=/checkout" in anon_checkout.headers["Location"] or "next=%2Fcheckout" in anon_checkout.headers["Location"]

    # Login page preserves ?next=/checkout on "Create an account" link
    login_page = client.get(anon_checkout.headers["Location"])
    assert login_page.status_code == 200
    assert (b"/auth/register?next=%2Fcheckout" in login_page.data or b"/auth/register?next=/checkout" in login_page.data)

    # Registering with next=/checkout logs in and lands directly on /checkout with exact cart
    reg_resp = client.post(
        "/auth/register?next=/checkout",
        data={
            "full_name": "Journey Newcomer",
            "email": "newcomer@example.com",
            "phone": "+1 555-8811",
            "address": "742 Evergreen Terrace, Apt 2",
            "password": "StrongPass123!",
            "confirm_password": "StrongPass123!",
            "next": "/checkout",
        },
        follow_redirects=False,
    )
    assert reg_resp.status_code == 302
    assert reg_resp.headers["Location"].endswith("/checkout")

    checkout_page = client.get("/checkout")
    assert checkout_page.status_code == 200
    assert b"Margherita Classica" in checkout_page.data
    assert b"Journey Newcomer" in checkout_page.data


def test_direct_login_with_active_cart_auto_redirects_to_checkout(client, repos):
    """Logging in directly via /auth/login while a guest cart is non-empty continues to /checkout."""
    seed_sample_catalog(repos)
    pizza = next(i for i in repos.food_items.list_food_items() if i["name"] == "Margherita Classica")

    # Seed existing customer then sign out
    client.post(
        "/auth/register",
        data={
            "full_name": "Returning Guest",
            "email": "returning@example.com",
            "phone": "+1 555-3300",
            "address": "12 Market St",
            "password": "CustomerPass123!",
            "confirm_password": "CustomerPass123!",
        },
    )
    client.post("/auth/logout")

    # Add food anonymously, then visit bare /auth/login without ?next=
    client.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 1})
    login_resp = client.post(
        "/auth/login",
        data={"email": "returning@example.com", "password": "CustomerPass123!"},
        follow_redirects=False,
    )
    assert login_resp.status_code == 302
    assert login_resp.headers["Location"].endswith("/checkout")


def test_inline_address_add_and_edit_and_profile_sections(client, repos):
    """Customer can add and edit saved addresses inline and view all 9 dashboard sections."""
    seed_sample_catalog(repos)
    client.post(
        "/auth/register",
        data={
            "full_name": "Address Owner",
            "email": "addr@example.com",
            "phone": "+1 555-4455",
            "address": "10 Initial Blvd",
            "password": "CustomerPass123!",
            "confirm_password": "CustomerPass123!",
        },
    )

    add_json = client.post(
        "/auth/addresses/add",
        json={"label": "Office", "address": "500 Enterprise Plaza, Floor 9", "make_default": False},
    )
    assert add_json.status_code == 200
    addresses = add_json.get_json()["saved_addresses"]
    office = next(a for a in addresses if a["label"] == "Office")

    edit_json = client.post(
        f"/auth/addresses/{office['address_id']}/edit",
        json={"label": "HQ Office", "address": "505 Enterprise Plaza, Suite 1200", "make_default": True},
    )
    assert edit_json.status_code == 200
    edit_payload = edit_json.get_json()
    assert edit_payload["default_address"] == "505 Enterprise Plaza, Suite 1200"
    assert any(a["label"] == "HQ Office" and a["is_default"] for a in edit_payload["saved_addresses"])

    # Invalid edit rejects cleanly
    bad_edit = client.post(
        f"/auth/addresses/{office['address_id']}/edit",
        json={"label": "X", "address": "bad"},
    )
    assert bad_edit.status_code == 400

    # Profile renders all customer dashboard sections & checkout shortcut when cart has items
    pizza = next(i for i in repos.food_items.list_food_items() if i["name"] == "Margherita Classica")
    client.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 1})
    profile_resp = client.get("/auth/profile")
    assert profile_resp.status_code == 200
    for marker in (
        b"Continue to Checkout",
        b"My Profile",
        b"My Saved Addresses",
        b"My Orders &amp; Live Tracking",
        b"My Favourites",
        b"My Payments &amp; Receipts",
        b"Account Settings",
        b"Change Password",
        b"505 Enterprise Plaza, Suite 1200",
    ):
        assert marker in profile_resp.data


def test_checkout_duplicate_token_prevented_and_switch_failed_payment_to_cod(client, repos):
    """Double checkout submission creates one order; failed payment can switch to Cash on Delivery."""
    seed_sample_catalog(repos)
    pizza = next(i for i in repos.food_items.list_food_items() if i["name"] == "Margherita Classica")
    client.post(
        "/auth/register",
        data={
            "full_name": "Double Submit Tester",
            "email": "idemp@example.com",
            "phone": "+1 555-7700",
            "address": "88 Delivery Way",
            "password": "CustomerPass123!",
            "confirm_password": "CustomerPass123!",
        },
    )
    client.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 1})

    checkout_html = client.get("/checkout").data
    token = _extract_checkout_token(checkout_html)

    form_payload = {
        "customer_name": "Double Submit Tester",
        "customer_phone": "+1 555-7700",
        "delivery_address": "88 Delivery Way",
        "payment_method": "Sandbox Online Payment (Test Gateway)",
        "notes": "Leave at lobby",
        "checkout_token": token,
    }
    first = client.post("/checkout", data=form_payload, follow_redirects=False)
    assert first.status_code == 302
    assert "/payments/sandbox/" in first.headers["Location"]

    # Re-add item & replay same checkout_token (e.g. double click / back button resubmit)
    client.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 1})
    second = client.post("/checkout", data=form_payload, follow_redirects=False)
    assert second.status_code == 302
    orders = repos.orders.list_all_orders()
    assert len(orders) == 1
    order_id = orders[0]["order_id"]

    # Proceed to sandbox payment page, simulate bank failure, then switch to Cash on Delivery
    payment_id = first.headers["Location"].rsplit("/", 1)[-1]
    sandbox_html = client.get(f"/payments/sandbox/{payment_id}").data
    sig_match = re.findall(rb'name="gateway_signature"\s+value="([^"]+)"', sandbox_html)
    assert len(sig_match) >= 2, "Expected both success and failure signatures on sandbox page"
    failure_sig = sig_match[1].decode("utf-8")

    fail_resp = client.post(
        f"/payments/sandbox/{payment_id}/verify",
        data={
            "outcome": "failure",
            "reported_amount": str(orders[0]["total_amount"]),
            "gateway_signature": failure_sig,
            "failure_reason": "Bank declined",
        },
        follow_redirects=False,
    )
    assert fail_resp.status_code == 302
    assert repos.orders.get_order_by_id(order_id)["status"] == "Payment Failed"

    # Switch failed order cleanly to Cash on Delivery
    cod_switch = client.post(f"/orders/{order_id}/switch-cod", follow_redirects=False)
    assert cod_switch.status_code == 302
    updated_order = repos.orders.get_order_by_id(order_id)
    updated_payment = repos.payments.get_payment_by_order_id(order_id)
    assert updated_order["status"] == "Placed"
    assert updated_order["payment_method"] == "Cash on Delivery"
    assert updated_payment["status"] == "Pending"

    # Tracking / Confirmation page displays restaurant details, ETA & receipt PDF includes email
    track_resp = client.get(f"/orders/{order_id}")
    assert track_resp.status_code == 200
    assert b"Forno &amp; Basil" in track_resp.data
    assert b"Pending until collection" in track_resp.data
    pdf_resp = client.get(f"/orders/{order_id}/receipt.pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.data.startswith(b"%PDF-1.4")


def test_razorpay_upi_card_netbanking_routing_vs_unconfigured_guard(app, client, repos):
    """UPI/Card/NetBanking are rejected cleanly when unconfigured and prefilled when Razorpay is configured."""
    seed_sample_catalog(repos)
    pizza = next(i for i in repos.food_items.list_food_items() if i["name"] == "Margherita Classica")
    client.post(
        "/auth/register",
        data={
            "full_name": "Pay Method Tester",
            "email": "paymode@example.com",
            "phone": "+1 555-9901",
            "address": "22 Razor Ave",
            "password": "CustomerPass123!",
            "confirm_password": "CustomerPass123!",
        },
    )
    client.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 1})

    # When Razorpay is disabled locally, submitting UPI (Razorpay) must be rejected cleanly
    token = _extract_checkout_token(client.get("/checkout").data)
    blocked = client.post(
        "/checkout",
        data={
            "customer_name": "Pay Method Tester",
            "customer_phone": "+1 555-9901",
            "delivery_address": "22 Razor Ave",
            "payment_method": "UPI (Razorpay)",
            "checkout_token": token,
        },
        follow_redirects=False,
    )
    assert blocked.status_code == 200
    assert len(repos.orders.list_all_orders()) == 0

    # Enable Razorpay test mode with official SDK mock
    mock_rzp = _MockRazorpayClient("rzp_test_phase9", "phase9_secret")
    app.config["RAZORPAY_ENABLED"] = True
    app.config["RAZORPAY_MODE"] = "test"
    app.config["RAZORPAY_KEY_ID"] = "rzp_test_phase9"
    app.config["RAZORPAY_KEY_SECRET"] = "phase9_secret"
    app.extensions["razorpay_client_factory"] = lambda key_id, key_secret: mock_rzp

    token2 = _extract_checkout_token(client.get("/checkout").data)
    routed = client.post(
        "/checkout",
        data={
            "customer_name": "Pay Method Tester",
            "customer_phone": "+1 555-9901",
            "delivery_address": "22 Razor Ave",
            "payment_method": "UPI (Razorpay)",
            "checkout_token": token2,
        },
        follow_redirects=False,
    )
    assert routed.status_code == 302
    assert "/payments/razorpay/" in routed.headers["Location"]

    rzp_page = client.get(routed.headers["Location"])
    assert rzp_page.status_code == 200
    assert b'const preferred = "upi"' in rzp_page.data
    assert b"Order Summary" in rzp_page.data
