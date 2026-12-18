"""Phase 10 tests: Zomato-style Leaflet map data, demo partner assignment, live tracking APIs, and persistence."""

from __future__ import annotations

from werkzeug.security import generate_password_hash

from scripts.seed_data import seed_sample_catalog


def _setup_users_and_order(client, repos):
    seed_sample_catalog(repos)
    admin = repos.users.create_user(
        {
            "full_name": "Tracking Admin",
            "email": "trackadmin@example.com",
            "phone": "+1 555-9000",
            "address": "HQ",
            "password_hash": generate_password_hash("AdminPass123!"),
            "role": "admin",
        }
    )
    client.post(
        "/auth/register",
        data={
            "full_name": "Map Customer",
            "email": "mapcust@example.com",
            "phone": "+1 555-9001",
            "address": "250 Broadway Ave, Apt 5C",
            "password": "CustomerPass123!",
            "confirm_password": "CustomerPass123!",
        },
    )
    dish = next(i for i in repos.food_items.list_food_items() if i["name"] == "Margherita Classica")
    client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 1})
    resp = client.post(
        "/checkout",
        data={
            "customer_name": "Map Customer",
            "customer_phone": "+1 555-9001",
            "delivery_address": "250 Broadway Ave, Apt 5C",
            "payment_method": "Cash on Delivery",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    order_id = resp.headers["Location"].rsplit("/", 1)[-1]
    return admin, order_id


def test_full_8_step_delivery_tracking_lifecycle_and_duplicate_partner_guard(client, repos):
    _, order_id = _setup_users_and_order(client, repos)

    # Customer tracking API exposes route polyline, restaurant & customer coords immediately
    t0 = client.get(f"/api/orders/{order_id}/tracking")
    assert t0.status_code == 200
    d0 = t0.get_json()
    assert d0["status"] == "Placed"
    assert len(d0["route"]["points"]) >= 10
    assert d0["route"]["is_simulated"] is True
    assert d0["delivery_partner"] is None
    initial_km = d0["route"]["distance_total_km"]
    assert initial_km > 0

    # Customer cannot call admin-only manual GPS coordinate endpoint
    forbidden_loc = client.post(
        f"/api/orders/{order_id}/tracking/location",
        json={"lat": 40.73, "lng": -73.99},
    )
    assert forbidden_loc.status_code == 403

    # Second customer gets 403 on tracking, partner & route APIs (IDOR protection)
    client.post("/auth/logout")
    client.post(
        "/auth/register",
        data={
            "full_name": "Other Shopper",
            "email": "othertrack@example.com",
            "phone": "+1 555-9099",
            "address": "11 Pine St",
            "password": "CustomerPass123!",
            "confirm_password": "CustomerPass123!",
        },
    )
    assert client.get(f"/api/orders/{order_id}/tracking").status_code == 403
    assert client.get(f"/api/orders/{order_id}/partner").status_code == 403
    assert client.get(f"/api/orders/{order_id}/route").status_code == 403
    client.post("/auth/logout")

    # Admin progresses order step-by-step: Confirmed -> Preparing -> Ready for Pickup
    assert client.post("/admin/login", data={"email": "trackadmin@example.com", "password": "AdminPass123!"}).status_code == 302
    for st in ("Confirmed", "Preparing", "Ready for Pickup"):
        r = client.post(
            f"/admin/orders/{order_id}/status",
            json={"status": st},
        )
        assert r.status_code == 200
        assert r.get_json()["tracking"]["status"] == st

    # Assign Delivery Partner -> transitions Ready for Pickup to Partner Assigned & sets demo partner details
    assign_ok = client.post(
        f"/admin/orders/{order_id}/assign-partner",
        json={"partner_id": "DP-DEMO-101"},
    )
    assert assign_ok.status_code == 200
    assigned_payload = assign_ok.get_json()["tracking"]
    assert assigned_payload["status"] == "Partner Assigned"
    assert assigned_payload["delivery_partner"]["name"] == "Aarav Mehta"
    assert assigned_payload["delivery_partner"]["is_demo"] is True

    # Duplicate delivery partner assignment MUST be rejected
    dup_assign = client.post(
        f"/admin/orders/{order_id}/assign-partner",
        json={"partner_id": "DP-DEMO-102"},
    )
    assert dup_assign.status_code == 400
    assert "already assigned" in dup_assign.get_json()["error"].lower()

    # Mark Picked Up -> simulation activates at route start
    pickup = client.post(f"/admin/orders/{order_id}/status", json={"status": "Picked Up"})
    assert pickup.status_code == 200
    pickup_data = pickup.get_json()["tracking"]
    assert pickup_data["status"] == "Picked Up"
    assert pickup_data["route"]["simulation_active"] is True
    start_coords = pickup_data["route"]["current_coords"]

    # Manual coordinate update by Admin validates bounds & persists
    bad_coords = client.post(f"/api/orders/{order_id}/tracking/location", json={"lat": 999, "lng": -73.99})
    assert bad_coords.status_code == 400

    # Customer logs back in & simulated movement ticks advance partner along route and persist in DB
    client.post("/auth/logout")
    client.post("/auth/login", data={"email": "mapcust@example.com", "password": "CustomerPass123!"})

    for _ in range(5):
        tick = client.post(f"/api/orders/{order_id}/tracking/advance")
        assert tick.status_code == 200

    moved = client.get(f"/api/orders/{order_id}/tracking").get_json()
    assert moved["route"]["route_index"] >= 5
    assert moved["route"]["current_coords"] != start_coords
    assert moved["status"] == "Out for Delivery"
    assert moved["route"]["distance_remaining_km"] < initial_km

    # Simulated page reload still shows exact persisted status & coordinates (never resets!)
    track_html = client.get(f"/orders/{order_id}")
    assert track_html.status_code == 200
    assert b"Out for Delivery" in track_html.data
    assert b"Aarav Mehta" in track_html.data
    assert b"leaflet" in track_html.data

    # Admin marks Delivered -> snaps to customer doorstep, ETA=0, distance=0, COD payment becomes Paid
    client.post("/auth/logout")
    client.post("/admin/login", data={"email": "trackadmin@example.com", "password": "AdminPass123!"})
    delivered = client.post(f"/admin/orders/{order_id}/status", json={"status": "Delivered"})
    assert delivered.status_code == 200
    final_data = delivered.get_json()["tracking"]
    assert final_data["status"] == "Delivered"
    assert final_data["route"]["distance_remaining_km"] == 0.0
    assert final_data["route"]["eta_minutes"] == 0
    assert final_data["route"]["simulation_active"] is False
    assert repos.orders.get_order_by_id(order_id)["payment_status"] == "Paid"
