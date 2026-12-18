"""Phase 5 tests: admin RBAC, login, restaurant/menu CRUD, order management, and stats."""

from __future__ import annotations

from werkzeug.security import generate_password_hash

from app.services.analytics_service import compute_admin_statistics
from app.services.order_service import PAYMENT_METHODS


def _create_user(repos, *, email: str, password: str, role: str, name: str = "User") -> dict:
    return repos.users.create_user(
        {
            "email": email,
            "full_name": name,
            "phone": "+1 555-0100",
            "address": "1 Admin Plaza",
            "password_hash": generate_password_hash(password),
            "role": role,
        }
    )


def test_admin_rbac_blocks_anonymous_and_customers(client, repos):
    _create_user(repos, email="cust@example.com", password="CustomerPass123", role="customer")

    # Anonymous redirected to /admin/login
    for path in ("/admin", "/admin/restaurants", "/admin/menu", "/admin/orders"):
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 302
        assert "/admin/login" in resp.headers["Location"]

    # Customer cannot sign in via /admin/login
    denied_login = client.post(
        "/admin/login",
        data={"email": "cust@example.com", "password": "CustomerPass123"},
        follow_redirects=True,
    )
    assert denied_login.status_code == 200
    assert b"Invalid credentials for this portal." in denied_login.data

    # Customer logged in via /auth/login gets 403 on admin routes
    client.post("/auth/login", data={"email": "cust@example.com", "password": "CustomerPass123"})
    for path in ("/admin", "/admin/restaurants", "/admin/menu", "/admin/orders"):
        assert client.get(path).status_code == 403
    assert client.post("/admin/restaurants/create", data={"name": "Hack"}).status_code == 403


def test_admin_restaurant_and_menu_crud(client, repos):
    _create_user(repos, email="admin@savorya.local", password="AdminPass123!", role="admin", name="Ops Admin")

    login_page = client.get("/admin/login")
    assert login_page.status_code == 200

    login_resp = client.post(
        "/admin/login",
        data={"email": "admin@savorya.local", "password": "AdminPass123!"},
        follow_redirects=False,
    )
    assert login_resp.status_code == 302
    assert login_resp.headers["Location"].rstrip("/").endswith("/admin")

    # Create restaurant
    client.post(
        "/admin/restaurants/create",
        data={
            "name": "Nordic Hearth",
            "cuisine": "Healthy Bowls",
            "address": "55 Pine St",
            "phone": "+1 555-0190",
            "delivery_time_mins": "22",
            "rating": "4.8",
            "description": "Wood-roasted grain bowls",
            "is_active": "on",
        },
        follow_redirects=True,
    )
    rest = next(r for r in repos.restaurants.list_restaurants() if r["name"] == "Nordic Hearth")

    # Edit restaurant
    edit_page = client.get(f"/admin/restaurants/{rest['restaurant_id']}/edit")
    assert edit_page.status_code == 200
    client.post(
        f"/admin/restaurants/{rest['restaurant_id']}/edit",
        data={
            "name": "Nordic Hearth Kitchen",
            "cuisine": "Healthy Bowls",
            "address": "55 Pine St",
            "phone": "+1 555-0190",
            "delivery_time_mins": "18",
            "rating": "4.9",
            "description": "Updated description",
            "is_active": "on",
        },
        follow_redirects=True,
    )
    assert repos.restaurants.get_restaurant_by_id(rest["restaurant_id"])["name"] == "Nordic Hearth Kitchen"

    # Create food item
    client.post(
        "/admin/menu/create",
        data={
            "restaurant_id": rest["restaurant_id"],
            "name": "Charred Salmon Quinoa",
            "category": "Healthy Bowls",
            "price": "16.50",
            "description": "Wild salmon with herbs",
            "is_available": "on",
        },
        follow_redirects=True,
    )
    item = repos.food_items.list_food_items(restaurant_id=rest["restaurant_id"])[0]
    assert item["price"] == 16.50

    # Edit food item & toggle availability
    assert client.get(f"/admin/menu/{item['item_id']}/edit").status_code == 200
    client.post(
        f"/admin/menu/{item['item_id']}/edit",
        data={
            "restaurant_id": rest["restaurant_id"],
            "name": "Charred Salmon Bowl",
            "category": "Healthy Bowls",
            "price": "17.25",
            "description": "Updated dish",
            "is_veg": "",
            "is_available": "on",
        },
    )
    assert repos.food_items.get_food_item_by_id(item["item_id"])["price"] == 17.25

    client.post(f"/admin/menu/{item['item_id']}/toggle")
    assert repos.food_items.get_food_item_by_id(item["item_id"])["is_available"] is False

    # Delete food item, then recreate another and verify restaurant deletion cascades
    client.post(f"/admin/menu/{item['item_id']}/delete")
    assert repos.food_items.get_food_item_by_id(item["item_id"]) is None

    extra = repos.food_items.create_food_item(
        {"restaurant_id": rest["restaurant_id"], "name": "Temp Dish", "category": "Sides", "price": 5.00}
    )
    client.post(f"/admin/restaurants/{rest['restaurant_id']}/delete")
    assert repos.restaurants.get_restaurant_by_id(rest["restaurant_id"]) is None
    assert repos.food_items.get_food_item_by_id(extra["item_id"]) is None


def test_admin_order_management_and_sales_statistics(client, repos):
    _create_user(repos, email="admin@savorya.local", password="AdminPass123!", role="admin")
    _create_user(repos, email="buyer@example.com", password="BuyerPass123!", role="customer", name="Alice Buyer")

    rest = repos.restaurants.create_restaurant(
        {"name": "Spice Craft", "cuisine": "Indian", "address": "12 Oak Rd", "is_active": True}
    )
    dish = repos.food_items.create_food_item(
        {"restaurant_id": rest["restaurant_id"], "name": "Tikka Bowl", "category": "Indian", "price": 20.00}
    )

    # Buyer places two orders: first stays delivered ($42.00), second gets cancelled ($23.99)
    client.post("/auth/login", data={"email": "buyer@example.com", "password": "BuyerPass123!"})

    client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 2})  # $40 -> free delivery + 2.00 tax = 42.00
    o1_loc = client.post(
        "/checkout",
        data={
            "customer_name": "Alice Buyer",
            "customer_phone": "+1 555-0144",
            "delivery_address": "88 Cloud St",
            "payment_method": PAYMENT_METHODS[0],
        },
        follow_redirects=False,
    ).headers["Location"]
    order1_id = o1_loc.rsplit("/", 1)[-1]

    client.post("/api/cart/add", json={"item_id": dish["item_id"], "quantity": 1})  # $20 + 2.99 + 1.00 = 23.99
    o2_loc = client.post(
        "/checkout",
        data={
            "customer_name": "Alice Buyer",
            "customer_phone": "+1 555-0144",
            "delivery_address": "88 Cloud St",
            "payment_method": PAYMENT_METHODS[0],
        },
        follow_redirects=False,
    ).headers["Location"]
    order2_id = o2_loc.rsplit("/", 1)[-1]

    client.post("/auth/logout")
    client.post("/admin/login", data={"email": "admin@savorya.local", "password": "AdminPass123!"})

    # Admin filters and views orders
    assert client.get("/admin/orders?status=Placed").status_code == 200
    assert client.get(f"/admin/orders/{order1_id}").status_code == 200

    # Progress order1 through statuses
    for next_status in ("Confirmed", "Preparing", "Out for Delivery", "Delivered"):
        resp = client.post(
            f"/admin/orders/{order1_id}/status",
            data={"status": next_status, "note": f"Moving to {next_status}"},
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert repos.orders.get_order_by_id(order1_id)["status"] == next_status

    # Cancel order2 via admin
    client.post(f"/admin/orders/{order2_id}/status", data={"status": "Cancelled"})

    stats = compute_admin_statistics(repos)
    assert stats["total_orders"] == 2
    assert stats["delivered_orders"] == 1
    assert stats["cancelled_orders"] == 1
    assert stats["active_orders"] == 0
    assert stats["total_revenue"] == 42.00  # Excludes cancelled order2
    assert stats["average_order_value"] == 42.00
    assert stats["top_restaurants"][0]["name"] == "Spice Craft"

    dash = client.get("/admin")
    assert dash.status_code == 200
    assert b"$42.00" in dash.data
    assert b"Spice Craft" in dash.data
