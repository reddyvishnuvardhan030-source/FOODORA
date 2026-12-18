"""Phase 4 tests: checkout, order placement, history, live tracking, and IDOR security."""

from __future__ import annotations

from app.services.order_service import PAYMENT_METHODS, update_order_status_admin
from scripts.seed_data import seed_sample_catalog


def _register_and_login(client, email: str, name: str = "Test Customer") -> None:
    client.post(
        "/auth/register",
        data={
            "full_name": name,
            "email": email,
            "phone": "+1 555-0199",
            "address": "100 Cloud Way, Suite 4",
            "password": "CustomerPass123",
            "confirm_password": "CustomerPass123",
        },
    )


def test_checkout_requires_login_and_nonempty_cart(client, repos):
    seed_sample_catalog(repos)

    # Anonymous user redirected to login
    anon = client.get("/checkout", follow_redirects=False)
    assert anon.status_code == 302
    assert "/auth/login" in anon.headers["Location"]

    # Logged in with empty cart redirects to /cart
    _register_and_login(client, "emptycart@example.com")
    empty = client.get("/checkout", follow_redirects=False)
    assert empty.status_code == 302
    assert empty.headers["Location"].endswith("/cart")


def test_place_order_computes_server_totals_clears_cart_and_tracks_status(client, app, repos):
    seed_sample_catalog(repos)
    forno = next(r for r in repos.restaurants.list_restaurants() if r["name"] == "Forno & Basil")
    pizza = next(
        i
        for i in repos.food_items.list_food_items(restaurant_id=forno["restaurant_id"])
        if i["name"] == "Margherita Classica"
    )  # $15.50

    _register_and_login(client, "buyer@example.com", "Buyer One")
    client.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 2})  # $31.00

    checkout_page = client.get("/checkout")
    assert checkout_page.status_code == 200
    assert b"Buyer One" in checkout_page.data
    assert b"Margherita Classica" in checkout_page.data

    # Submit checkout (include spoofed total_amount to prove server ignores client totals)
    place_resp = client.post(
        "/checkout",
        data={
            "customer_name": "Buyer One",
            "customer_phone": "+1 555-0199",
            "delivery_address": "100 Cloud Way, Suite 4",
            "payment_method": PAYMENT_METHODS[0],
            "notes": "Ring doorbell twice",
            "total_amount": "0.01",
        },
        follow_redirects=False,
    )
    assert place_resp.status_code == 302
    assert "/orders/" in place_resp.headers["Location"]

    order_id = place_resp.headers["Location"].rsplit("/", 1)[-1]
    order = repos.orders.get_order_by_id(order_id)
    assert order is not None
    assert order["subtotal"] == 31.00
    assert order["delivery_fee"] == 2.99
    assert order["tax"] == 1.55
    assert order["total_amount"] == 35.54  # Client spoofed 0.01 was ignored
    assert order["status"] == "Placed"
    assert order["notification_log"][0]["provider"] == "disabled"
    assert order["notification_log"][0]["status"] == "skipped"

    # Cart cleared after checkout
    assert client.get("/api/cart").get_json()["cart"]["item_count"] == 0

    # History page lists the order
    history_resp = client.get("/orders")
    assert history_resp.status_code == 200
    assert b"Forno &amp; Basil" in history_resp.data
    assert order_id[:8].upper().encode() in history_resp.data

    # Advance status via admin service and verify tracking page + status API
    for status_name in ("Confirmed", "Preparing", "Out for Delivery", "Delivered"):
        update_order_status_admin(repos.orders, app.config, order_id, status_name)

    api_status = client.get(f"/api/orders/{order_id}/status")
    assert api_status.status_code == 200
    payload = api_status.get_json()
    assert payload["status"] == "Delivered"
    assert len(payload["status_history"]) == 5

    track_page = client.get(f"/orders/{order_id}")
    assert track_page.status_code == 200
    assert b"Delivered" in track_page.data
    assert b"Ring doorbell twice" in track_page.data


def test_order_idor_protection_and_pending_cancellation(client, app, repos):
    seed_sample_catalog(repos)
    item = repos.food_items.list_food_items()[0]

    # User A places order
    _register_and_login(client, "usera@example.com", "User A")
    client.post("/api/cart/add", json={"item_id": item["item_id"], "quantity": 1})
    resp = client.post(
        "/checkout",
        data={
            "customer_name": "User A",
            "customer_phone": "+1 555-0101",
            "delivery_address": "11 Alpha St",
            "payment_method": PAYMENT_METHODS[0],
        },
        follow_redirects=False,
    )
    order_id = resp.headers["Location"].rsplit("/", 1)[-1]
    client.post("/auth/logout")

    # User B cannot view, poll, or cancel User A's order
    _register_and_login(client, "userb@example.com", "User B")
    assert client.get(f"/orders/{order_id}").status_code == 403
    assert client.get(f"/api/orders/{order_id}/status").status_code == 403
    assert client.post(f"/orders/{order_id}/cancel").status_code == 403

    # User A logs back in and cancels while Pending
    client.post("/auth/logout")
    client.post("/auth/login", data={"email": "usera@example.com", "password": "CustomerPass123"})

    cancel_resp = client.post(f"/orders/{order_id}/cancel", follow_redirects=True)
    assert cancel_resp.status_code == 200
    assert b"Order Cancelled" in cancel_resp.data

    # Cannot cancel again or after Confirmed
    re_cancel = client.post(f"/orders/{order_id}/cancel", follow_redirects=True)
    assert b"can no longer be cancelled" in re_cancel.data
