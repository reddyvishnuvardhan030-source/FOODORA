"""Phase 7 audit tests: 3-role RBAC, profiles, menu discounts, coupons, sandbox HMAC payments, PDF receipts, analytics & rate limiting."""

from __future__ import annotations

import io
import re
import zlib
from werkzeug.security import generate_password_hash

from app import create_app
from app.config import TestingConfig
from app.services.analytics_service import compute_admin_statistics
from app.services.payment_service import compute_gateway_signature


_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01"
    b"\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _create_user(repos, *, email: str, password: str, role: str, name: str = "User", **extra) -> dict:
    payload = {
        "email": email,
        "full_name": name,
        "phone": "+1 555-0100",
        "address": "100 Enterprise Ave",
        "password_hash": generate_password_hash(password),
        "role": role,
    }
    payload.update(extra)
    return repos.users.create_user(payload)


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    """Decompress FlateDecode PDF content streams to inspect embedded receipt text."""
    assert pdf_bytes.startswith(b"%PDF-1.4")
    assert pdf_bytes.rstrip().endswith(b"%%EOF")
    streams = re.findall(rb"stream\r?\n(.*?)\r?\nendstream", pdf_bytes, flags=re.S)
    decoded_parts = []
    for raw in streams:
        try:
            decoded_parts.append(zlib.decompress(raw).decode("latin-1", errors="ignore"))
        except zlib.error:
            decoded_parts.append(raw.decode("latin-1", errors="ignore"))
    return "\n".join(decoded_parts)


def test_three_role_rbac_and_backend_price_protection(client, repos):
    _create_user(repos, email="admin@savorya.local", password="AdminPass123!", role="admin", name="Chief Admin")
    _create_user(repos, email="cust@savorya.local", password="CustomerPass123", role="customer", name="Jane Customer")
    rest1 = repos.restaurants.create_restaurant(
        {"name": "Kitchen One", "cuisine": "Pizza", "address": "10 Oak St", "is_active": True}
    )
    rest2 = repos.restaurants.create_restaurant(
        {"name": "Kitchen Two", "cuisine": "Burgers", "address": "20 Pine St", "is_active": True}
    )
    item1 = repos.food_items.create_food_item(
        {
            "restaurant_id": rest1["restaurant_id"],
            "name": "Truffle Pizza",
            "category": "Pizza",
            "price": 24.00,
            "discounted_price": 19.00,
            "is_available": True,
        }
    )
    _create_user(
        repos,
        email="chef@savorya.local",
        password="EmployeePass123",
        role="employee",
        name="Chef Leo",
        employee_id="EMP-101",
        employee_role="Kitchen Manager",
        assigned_restaurant_id=rest1["restaurant_id"],
        responsibilities="Manage Kitchen One prep workflow",
        is_active=True,
    )

    # Portal isolation at login
    resp_emp_on_cust = client.post(
        "/auth/login",
        data={"email": "chef@savorya.local", "password": "EmployeePass123"},
        follow_redirects=True,
    )
    assert b"Invalid email or password" in resp_emp_on_cust.data or b"portal" in resp_emp_on_cust.data

    resp_cust_on_emp = client.post(
        "/employee/login",
        data={"email": "cust@savorya.local", "password": "CustomerPass123"},
        follow_redirects=True,
    )
    assert b"Invalid credentials for this portal." in resp_cust_on_emp.data

    # Customer cannot hit admin or employee APIs/routes
    client.post("/auth/login", data={"email": "cust@savorya.local", "password": "CustomerPass123"})
    for admin_post, payload in (
        (f"/admin/menu/{item1['item_id']}/edit", {"name": "Hack", "price": "0.01", "restaurant_id": rest1["restaurant_id"], "category": "Pizza"}),
        ("/admin/menu/create", {"name": "Hack", "price": "1.00", "restaurant_id": rest1["restaurant_id"], "category": "Pizza"}),
        (f"/admin/menu/{item1['item_id']}/delete", {}),
        ("/admin/settings", {"tax_percent": "0", "delivery_fee": "0", "free_delivery_threshold": "0"}),
        ("/admin/coupons", {"code": "FREE100", "discount_type": "percent", "discount_value": "100"}),
        ("/admin/employees/create", {"full_name": "X", "email": "x@x.com", "password": "Password123"}),
        ("/admin/categories", {"action": "add", "name": "Freebies"}),
    ):
        assert client.post(admin_post, data=payload).status_code == 403
    assert client.get("/employee").status_code == 403
    client.post("/auth/logout")

    # Employee cannot access admin pricing/menu/employees/settings/audit routes or customer checkout
    client.post("/employee/login", data={"email": "chef@savorya.local", "password": "EmployeePass123"})
    for forbidden_get in ("/admin", "/admin/menu", "/admin/settings", "/admin/coupons", "/admin/employees", "/admin/payments", "/admin/audit-logs"):
        assert client.get(forbidden_get).status_code == 403
    for forbidden_post, payload in (
        (f"/admin/menu/{item1['item_id']}/edit", {"price": "1.00", "name": "Hacked"}),
        ("/admin/menu/create", {"name": "Fake Dish", "price": "5.00"}),
        ("/admin/settings", {"tax_percent": "1.0"}),
        ("/checkout", {"delivery_address": "Somewhere"}),
    ):
        assert client.post(forbidden_post, data=payload).status_code == 403

    # Employee read-only menu + own profile update cannot escalate role or assigned restaurant
    assert client.get("/employee/menu").status_code == 200
    assert b"Truffle Pizza" in client.get("/employee/menu").data
    client.post(
        "/employee/profile",
        data={
            "action": "profile",
            "full_name": "Chef Leo Updated",
            "phone": "+1 555-8888",
            "role": "admin",
            "employee_id": "EMP-HACKED",
            "assigned_restaurant_id": "",
        },
    )
    chef_after = repos.users.get_user_by_email("chef@savorya.local")
    assert chef_after["full_name"] == "Chef Leo Updated"
    assert chef_after["role"] == "employee"
    assert chef_after["employee_id"] == "EMP-101"
    assert chef_after["assigned_restaurant_id"] == rest1["restaurant_id"]

    # Confirm rest2 exists for scope isolation checks next
    assert rest2["restaurant_id"] != rest1["restaurant_id"]


def test_employee_order_scope_transitions_and_deactivation(client, repos):
    rest1 = repos.restaurants.create_restaurant({"name": "R1 Bistro", "cuisine": "Italian", "address": "1 St", "is_active": True})
    rest2 = repos.restaurants.create_restaurant({"name": "R2 Sushi", "cuisine": "Asian", "address": "2 St", "is_active": True})
    d1 = repos.food_items.create_food_item({"restaurant_id": rest1["restaurant_id"], "name": "Pasta", "category": "Pizza", "price": 15.00})
    d2 = repos.food_items.create_food_item({"restaurant_id": rest2["restaurant_id"], "name": "Roll", "category": "Asian", "price": 12.00})
    _create_user(repos, email="c1@example.com", password="CustomerPass123", role="customer", name="Customer C1")
    chef = _create_user(
        repos,
        email="kchef@example.com",
        password="EmployeePass123",
        role="employee",
        name="Kitchen Mgr",
        employee_id="EMP-201",
        employee_role="Kitchen Manager",
        assigned_restaurant_id=rest1["restaurant_id"],
        is_active=True,
    )
    courier = _create_user(
        repos,
        email="courier@example.com",
        password="EmployeePass123",
        role="employee",
        name="Courier Sam",
        employee_id="EMP-202",
        employee_role="Delivery Courier",
        assigned_restaurant_id="",
        is_active=True,
    )
    _create_user(repos, email="adm@example.com", password="AdminPass123!", role="admin", name="Admin One")

    # Place order at R1 and R2
    client.post("/auth/login", data={"email": "c1@example.com", "password": "CustomerPass123"})
    client.post("/api/cart/add", json={"item_id": d1["item_id"], "quantity": 1})
    o1_id = client.post(
        "/checkout",
        data={"customer_name": "Customer C1", "customer_phone": "+1 555-0100", "delivery_address": "10 Main St", "payment_method": "Cash on Delivery"},
        follow_redirects=False,
    ).headers["Location"].rsplit("/", 1)[-1]
    client.post("/api/cart/add", json={"item_id": d2["item_id"], "quantity": 1})
    o2_id = client.post(
        "/checkout",
        data={"customer_name": "Customer C1", "customer_phone": "+1 555-0100", "delivery_address": "10 Main St", "payment_method": "Cash on Delivery"},
        follow_redirects=False,
    ).headers["Location"].rsplit("/", 1)[-1]
    client.post("/auth/logout")

    # Kitchen Manager sees o1, blocked from o2 (different restaurant)
    client.post("/employee/login", data={"email": "kchef@example.com", "password": "EmployeePass123"})
    assert client.get(f"/employee/orders/{o1_id}").status_code == 200
    assert client.get(f"/employee/orders/{o2_id}").status_code == 403
    assert client.post(f"/employee/orders/{o2_id}/status", data={"status": "Confirmed"}).status_code == 403

    # Kitchen Manager progresses Placed -> Confirmed -> Preparing -> Ready for Pickup
    for st in ("Confirmed", "Preparing", "Ready for Pickup"):
        r = client.post(f"/employee/orders/{o1_id}/status", data={"status": st}, follow_redirects=True)
        assert r.status_code == 200
        assert repos.orders.get_order_by_id(o1_id)["status"] == st

    # Kitchen Manager CANNOT mark Delivered (Courier-only role transition)
    assert client.post(f"/employee/orders/{o1_id}/status", data={"status": "Delivered"}).status_code == 403
    client.post("/auth/logout")

    # Courier progresses Ready for Pickup -> Out for Delivery -> Delivered (auto-collects COD)
    client.post("/employee/login", data={"email": "courier@example.com", "password": "EmployeePass123"})
    assert client.post(f"/employee/orders/{o1_id}/status", data={"status": "Out for Delivery"}).status_code == 302
    assert client.post(f"/employee/orders/{o1_id}/status", data={"status": "Delivered"}).status_code == 302
    o1_final = repos.orders.get_order_by_id(o1_id)
    assert o1_final["status"] == "Delivered"
    assert o1_final["payment_status"] == "Paid"
    assert o1_final["status_history"][-1]["actor_name"] == "Courier Sam"
    assert o1_final["status_history"][-1]["actor_role"] == "employee"
    client.post("/auth/logout")

    # Admin deactivates Kitchen Manager while session active -> next request immediately revoked
    client.post("/employee/login", data={"email": "kchef@example.com", "password": "EmployeePass123"})
    assert client.get("/employee").status_code == 200
    repos.users.update_user(chef["user_id"], {"is_active": False})
    revoked = client.get("/employee", follow_redirects=False)
    assert revoked.status_code == 302
    assert "/login" in revoked.headers["Location"]
    assert courier["employee_id"] == "EMP-202"


def test_customer_profile_photo_addresses_favorites_and_password_change(client, repos):
    rest = repos.restaurants.create_restaurant({"name": "Flora Kitchen", "cuisine": "Healthy Bowls", "address": "5 Oak", "is_active": True})
    dish = repos.food_items.create_food_item({"restaurant_id": rest["restaurant_id"], "name": "Matcha Tart", "category": "Desserts", "price": 9.50})

    client.post(
        "/auth/register",
        data={
            "full_name": "Elena Vance",
            "email": "elena@example.com",
            "phone": "+1 555-0123",
            "address": "22 Elm St",
            "password": "OldPassword123",
            "confirm_password": "OldPassword123",
        },
    )

    # Profile photo upload (valid PNG + reject spoofed txt renamed png)
    bad_upload = client.post(
        "/auth/profile",
        data={
            "action": "profile",
            "full_name": "Elena Vance",
            "phone": "+1 555-0123",
            "address": "22 Elm St",
            "profile_photo_file": (io.BytesIO(b"not-an-image"), "evil.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert b"valid image" in bad_upload.data or b"PNG" in bad_upload.data

    good_upload = client.post(
        "/auth/profile",
        data={
            "action": "profile",
            "full_name": "Elena V.",
            "phone": "+1 555-0199",
            "address": "22 Elm St",
            "profile_photo_file": (io.BytesIO(_TINY_PNG), "avatar.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert good_upload.status_code == 200
    elena = repos.users.get_user_by_email("elena@example.com")
    assert elena["profile_photo_url"].startswith("/static/uploads/profiles/")

    # Saved address book add / set default / delete
    client.post(
        "/auth/profile",
        data={"action": "add_address", "label": "Office", "new_address": "500 Tech Park Suite 9", "make_default": "on"},
    )
    elena = repos.users.get_user_by_email("elena@example.com")
    assert len(elena["saved_addresses"]) >= 2
    assert elena["address"] == "500 Tech Park Suite 9"
    office_id = next(a["address_id"] for a in elena["saved_addresses"] if a["label"] == "Office")
    primary_id = next(a["address_id"] for a in elena["saved_addresses"] if a["address_id"] != office_id)
    client.post(f"/auth/addresses/{primary_id}/default")
    client.post(f"/auth/addresses/{office_id}/delete")
    elena = repos.users.get_user_by_email("elena@example.com")
    assert len(elena["saved_addresses"]) == 1

    # Favorites toggle JSON
    fav1 = client.post(
        "/auth/favorites/toggle",
        json={"kind": "restaurant", "target_id": rest["restaurant_id"]},
        headers={"Accept": "application/json"},
    ).get_json()
    assert fav1["favorited"] is True
    fav2 = client.post(
        "/auth/favorites/toggle",
        json={"kind": "item", "target_id": dish["item_id"]},
        headers={"Accept": "application/json"},
    ).get_json()
    assert fav2["favorited"] is True
    assert client.get("/auth/profile").status_code == 200

    # Password change
    client.post(
        "/auth/profile",
        data={
            "action": "password",
            "current_password": "OldPassword123",
            "new_password": "NewPassword456!",
            "confirm_password": "NewPassword456!",
        },
    )
    client.post("/auth/logout")
    fail_old = client.post("/auth/login", data={"email": "elena@example.com", "password": "OldPassword123"}, follow_redirects=True)
    assert b"Invalid email or password" in fail_old.data
    ok_new = client.post("/auth/login", data={"email": "elena@example.com", "password": "NewPassword456!"}, follow_redirects=False)
    assert ok_new.status_code == 302


def test_sandbox_payment_tamper_failure_retry_success_refund_and_pdf_receipt(client, app, repos):
    admin = _create_user(repos, email="adm2@example.com", password="AdminPass123!", role="admin", name="Ops Admin")
    _create_user(repos, email="other@example.com", password="CustomerPass123", role="customer", name="Other Buyer")
    rest = repos.restaurants.create_restaurant(
        {"name": "Saffron Table", "cuisine": "Indian", "address": "77 Cedar Blvd", "phone": "+1 555-7777", "is_active": True}
    )
    dish = repos.food_items.create_food_item(
        {
            "restaurant_id": rest["restaurant_id"],
            "name": "Butter Chicken",
            "category": "Indian",
            "price": 25.00,
            "discounted_price": 20.00,
            "is_featured": True,
            "prep_time_mins": 20,
        }
    )
    repos.coupons.create_coupon(
        {
            "code": "SAVE10",
            "description": "10% off orders",
            "discount_type": "percent",
            "discount_value": 10.0,
            "min_order_amount": 15.0,
            "is_active": True,
        }
    )

    # Customer adds 2 discounted dishes ($40.00 -> SAVE10 gives -$4.00 -> $36.00 >= $35 free delivery -> tax 5% of $36 = $1.80 -> Total $37.80)
    client.post(
        "/auth/register",
        data={
            "full_name": "Marcus Cole",
            "email": "marcus@example.com",
            "phone": "+1 555-3333",
            "address": "901 Cloud Blvd",
            "password": "CustomerPass123",
            "confirm_password": "CustomerPass123",
        },
    )
    client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 2})
    coupon_res = client.post("/api/cart/coupon", json={"coupon_code": "SAVE10"})
    assert coupon_res.status_code == 200
    cart_summary = coupon_res.get_json()["cart"]
    assert cart_summary["subtotal"] == 40.00
    assert cart_summary["discount_amount"] == 4.00
    assert cart_summary["delivery_fee"] == 0.00
    assert cart_summary["tax"] == 1.80
    assert cart_summary["total_amount"] == 37.80

    checkout_resp = client.post(
        "/checkout",
        data={
            "customer_name": "Marcus Cole",
            "customer_phone": "+1 555-3333",
            "delivery_address": "901 Cloud Blvd",
            "payment_method": "Sandbox Online Payment (Test Gateway)",
            "total_amount": "0.01",
        },
        follow_redirects=False,
    )
    assert checkout_resp.status_code == 302
    assert "/payments/sandbox/" in checkout_resp.headers["Location"]
    payment_id = checkout_resp.headers["Location"].rsplit("/", 1)[-1]
    payment = repos.payments.get_payment_by_id(payment_id)
    order_id = payment["order_id"]
    order = repos.orders.get_order_by_id(order_id)
    assert order["status"] == "Pending Payment"
    assert order["total_amount"] == 37.80
    assert "card_number" not in payment and "cvv" not in payment

    # Receipt unavailable before payment verification
    assert client.get(f"/orders/{order_id}/receipt.pdf").status_code == 400

    # Tampered signature or amount rejected with 400
    tamper_sig = client.post(
        f"/payments/sandbox/{payment_id}/verify",
        data={
            "outcome": "success",
            "reported_amount": "37.80",
            "gateway_signature": "forged-hmac-signature",
            "gateway_tx_ref": "SBX-FAKE",
        },
    )
    assert tamper_sig.status_code == 400
    assert repos.payments.get_payment_by_id(payment_id)["status"] == "Initiated"

    valid_success_sig = compute_gateway_signature(
        app.config,
        payment_id=payment_id,
        order_id=order_id,
        amount=37.80,
        nonce=payment["gateway_nonce"],
        outcome="success",
    )
    tamper_amt = client.post(
        f"/payments/sandbox/{payment_id}/verify",
        data={
            "outcome": "success",
            "reported_amount": "1.00",
            "gateway_signature": valid_success_sig,
            "gateway_tx_ref": "SBX-FAKE",
        },
    )
    assert tamper_amt.status_code == 400

    # Genuine failure flow -> order Payment Failed -> retry creates new payment -> verified success
    valid_fail_sig = compute_gateway_signature(
        app.config,
        payment_id=payment_id,
        order_id=order_id,
        amount=37.80,
        nonce=payment["gateway_nonce"],
        outcome="failure",
    )
    fail_resp = client.post(
        f"/payments/sandbox/{payment_id}/verify",
        data={
            "outcome": "failure",
            "reported_amount": "37.80",
            "gateway_signature": valid_fail_sig,
            "failure_reason": "Simulated card decline",
        },
        follow_redirects=False,
    )
    assert fail_resp.status_code == 302
    assert repos.orders.get_order_by_id(order_id)["status"] == "Payment Failed"

    retry_resp = client.post(f"/orders/{order_id}/retry-payment", follow_redirects=False)
    assert retry_resp.status_code == 302
    retry_payment_id = retry_resp.headers["Location"].rsplit("/", 1)[-1]
    assert retry_payment_id != payment_id
    retry_payment = repos.payments.get_payment_by_id(retry_payment_id)
    retry_ok_sig = compute_gateway_signature(
        app.config,
        payment_id=retry_payment_id,
        order_id=order_id,
        amount=37.80,
        nonce=retry_payment["gateway_nonce"],
        outcome="success",
    )
    ok_resp = client.post(
        f"/payments/sandbox/{retry_payment_id}/verify",
        data={
            "outcome": "success",
            "reported_amount": "37.80",
            "gateway_signature": retry_ok_sig,
            "gateway_tx_ref": "SBX-OK-998877",
        },
        follow_redirects=False,
    )
    assert ok_resp.status_code == 302
    paid_order = repos.orders.get_order_by_id(order_id)
    assert paid_order["status"] == "Placed"
    assert paid_order["payment_status"] == "Paid"
    assert paid_order["receipt_number"].startswith("RCP-")

    # HTML & PDF receipt verification
    html_receipt = client.get(f"/orders/{order_id}/receipt")
    assert html_receipt.status_code == 200
    assert paid_order["receipt_number"].encode() in html_receipt.data

    pdf_resp = client.get(f"/orders/{order_id}/receipt.pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.mimetype == "application/pdf"
    assert f"{paid_order['receipt_number']}.pdf" in pdf_resp.headers["Content-Disposition"]

    pdf_text = _extract_pdf_text(pdf_resp.data)
    for expected_snippet in (
        "Saffron Table",
        "+1 555-7777",
        paid_order["receipt_number"],
        order_id[:8].upper(),
        "Marcus Cole",
        "901 Cloud Blvd",
        "Butter Chicken",
        "$20.00",
        "$40.00",
        "-$4.00",
        "$1.80",
        "FREE",
        "$37.80",
        "Sandbox Online Payment",
        "SBX-OK-998877",
        "Paid",
    ):
        assert expected_snippet in pdf_text, f"Missing {expected_snippet!r} inside generated PDF receipt"

    # IDOR check on receipt download
    client.post("/auth/logout")
    client.post("/auth/login", data={"email": "other@example.com", "password": "CustomerPass123"})
    assert client.get(f"/orders/{order_id}/receipt.pdf").status_code == 403
    client.post("/auth/logout")

    # Admin new management consoles, refund workflow, analytics & audit logs
    client.post("/admin/login", data={"email": "adm2@example.com", "password": "AdminPass123!"})
    for route in ("/admin", "/admin/categories", "/admin/coupons", "/admin/settings", "/admin/employees", "/admin/customers", "/admin/payments", "/admin/audit-logs"):
        assert client.get(route).status_code == 200

    # Admin updates settings, adds category, refunds order
    client.post("/admin/categories", data={"action": "add", "name": "Artisan Bread"})
    assert "Artisan Bread" in repos.settings.get_setting("categories")["items"]
    client.post("/admin/settings", data={"tax_percent": "8.0", "delivery_fee": "3.50", "free_delivery_threshold": "40.00"})
    assert repos.settings.get_setting("pricing")["tax_rate"] == 0.08

    client.post(f"/admin/orders/{order_id}/refund", data={"action": "pending", "reason": "Late delivery test"})
    assert repos.orders.get_order_by_id(order_id)["status"] == "Refund Pending"
    client.post(f"/admin/orders/{order_id}/refund", data={"action": "complete", "reason": "Refund settled"})
    assert repos.orders.get_order_by_id(order_id)["status"] == "Refunded"

    logs = repos.audit_logs.list_audit_logs(limit=50)
    actions = {entry["action"] for entry in logs}
    assert {"ADD_CATEGORY", "UPDATE_FINANCIAL_SETTINGS", "REFUND_PENDING", "REFUND_COMPLETE"}.issubset(actions)

    stats = compute_admin_statistics(repos)
    assert stats["payment_stats"]["refunded_count"] == 1
    assert stats["payment_stats"]["refunded_volume"] == 37.80
    assert admin["role"] == "admin"


def test_rate_limiting_enforces_429_on_auth_flood(tmp_path):
    class RateLimitConfig(TestingConfig):
        LOCAL_DB_PATH = str(tmp_path / "ratelimit.db")
        RATE_LIMIT_ENABLED = True
        AUTH_RATE_LIMIT_MAX = 3
        AUTH_RATE_LIMIT_WINDOW_SECS = 60

    limited_app = create_app(RateLimitConfig)
    c = limited_app.test_client()
    for _ in range(3):
        resp = c.post("/auth/login", data={"email": "nobody@example.com", "password": "WrongPassword123"})
        assert resp.status_code == 200
    fourth = c.post("/auth/login", data={"email": "nobody@example.com", "password": "WrongPassword123"})
    assert fourth.status_code == 429
