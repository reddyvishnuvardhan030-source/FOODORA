"""Phase 11 tests: fixed collapsible left sidebar links, active tracking shortcut, map overview, and support."""

from __future__ import annotations

from scripts.seed_data import seed_sample_catalog


def test_sidebar_renders_all_ten_links_and_pages_work(client, repos):
    seed_sample_catalog(repos)

    home = client.get("/")
    assert home.status_code == 200
    assert b'id="savorya-left-sidebar"' in home.data
    assert b'id="savoryaMobileSidebar"' in home.data
    assert b'id="sidebar-collapse-btn"' in home.data

    for label in (
        b"Dashboard",
        b"My Orders",
        b"Live Order Tracking",
        b"Restaurants",
        b"Food Categories",
        b"Cart",
        b"My Profile",
        b"Delivery Map",
        b"Help &amp; Support",
        b"Settings",
    ):
        assert label in home.data

    # Public routes linked by sidebar render cleanly
    map_resp = client.get("/delivery-map")
    assert map_resp.status_code == 200
    assert b"Savorya Delivery Map" in map_resp.data
    assert b"Forno &amp; Basil" in map_resp.data

    support_resp = client.get("/support")
    assert support_resp.status_code == 200
    assert b"Help &amp; Support" in support_resp.data
    assert b"Restaurant Contact Directory" in support_resp.data

    # Guest clicking /orders/live redirects to login preserving ?next=/orders/live
    guest_live = client.get("/orders/live", follow_redirects=False)
    assert guest_live.status_code == 302
    assert "/auth/login" in guest_live.headers["Location"]
    assert "orders/live" in guest_live.headers["Location"] or "orders%2Flive" in guest_live.headers["Location"]


def test_live_order_tracking_shortcut_redirects_to_active_order_with_map(client, repos):
    seed_sample_catalog(repos)
    client.post(
        "/auth/register",
        data={
            "full_name": "Sidebar Customer",
            "email": "sidebarcust@example.com",
            "phone": "+1 555-8800",
            "address": "45 Oak Avenue",
            "password": "CustomerPass123!",
            "confirm_password": "CustomerPass123!",
        },
    )

    # Zero orders redirects cleanly to /orders history with guidance
    empty_live = client.get("/orders/live", follow_redirects=False)
    assert empty_live.status_code == 302
    assert empty_live.headers["Location"].endswith("/orders")

    # Place an order and confirm /orders/live opens the active order tracking page
    dish = next(i for i in repos.food_items.list_food_items() if i["name"] == "Margherita Classica")
    client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 1})
    place = client.post(
        "/checkout",
        data={
            "customer_name": "Sidebar Customer",
            "customer_phone": "+1 555-8800",
            "delivery_address": "45 Oak Avenue",
            "payment_method": "Cash on Delivery",
        },
        follow_redirects=False,
    )
    order_id = place.headers["Location"].rsplit("/", 1)[-1]

    live = client.get("/orders/live", follow_redirects=False)
    assert live.status_code == 302
    assert live.headers["Location"].endswith(f"/orders/{order_id}")

    # Delivery map page also plots the active order route when logged in
    map_logged_in = client.get("/delivery-map")
    assert map_logged_in.status_code == 200
    assert order_id[:8].upper().encode() in map_logged_in.data

    # Support page displays recent order quick link
    support_logged_in = client.get("/support")
    assert support_logged_in.status_code == 200
    assert order_id[:8].upper().encode() in support_logged_in.data
