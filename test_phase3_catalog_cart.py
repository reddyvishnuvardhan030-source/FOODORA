"""Phase 3 tests: catalog seed, restaurant search, food menus, and cart operations."""

from __future__ import annotations

import re

from app import create_app
from app.config import TestingConfig
from app.services.seed_service import SOUTH_INDIAN_RESTAURANTS
from scripts.seed_data import SAMPLE_RESTAURANTS, seed_sample_catalog


def test_seed_catalog_is_idempotent(repos):
    expected_restaurants = len(SAMPLE_RESTAURANTS) + len(SOUTH_INDIAN_RESTAURANTS)
    expected_items = sum(len(r["items"]) for r in SAMPLE_RESTAURANTS) + sum(
        len(r["items"]) for r in SOUTH_INDIAN_RESTAURANTS
    )

    first = seed_sample_catalog(repos)
    assert first["restaurants_created"] == expected_restaurants
    assert first["items_created"] == expected_items

    second = seed_sample_catalog(repos)
    assert second["restaurants_created"] == 0
    assert second["items_created"] == 0


def test_restaurant_listing_search_and_category_filtering(client, repos):
    seed_sample_catalog(repos)

    # Homepage shows featured kitchens once seeded
    home = client.get("/")
    assert home.status_code == 200
    assert b"Featured Kitchens Near You" in home.data
    assert b"Forno &amp; Basil" in home.data

    # All active restaurants displayed
    resp = client.get("/restaurants")
    assert resp.status_code == 200
    assert b"Forno &amp; Basil" in resp.data
    assert b"Saffron &amp; Tandoor" in resp.data

    # Search by dish name finds the matching restaurant
    dish_search = client.get("/restaurants?q=Tonkotsu")
    assert dish_search.status_code == 200
    assert b"Kuro Ramen &amp; Bao" in dish_search.data
    assert b"Forno &amp; Basil" not in dish_search.data

    # Filter by cuisine
    cuisine_resp = client.get("/restaurants?cuisine=Indian")
    assert cuisine_resp.status_code == 200
    assert b"Saffron &amp; Tandoor" in cuisine_resp.data
    assert b"Iron Grill Smashhouse" not in cuisine_resp.data

    # Filter by food category (e.g. Desserts matches Verdant Harvest & Velvet Crumb)
    cat_resp = client.get("/restaurants?category=Desserts")
    assert cat_resp.status_code == 200
    assert b"Velvet Crumb Patisserie" in cat_resp.data
    assert b"Verdant Harvest Kitchen" in cat_resp.data


def test_restaurant_detail_menu_filters_and_404(client, repos):
    seed_sample_catalog(repos)
    forno = next(r for r in repos.restaurants.list_restaurants() if r["name"] == "Forno & Basil")

    menu_resp = client.get(f"/restaurants/{forno['restaurant_id']}")
    assert menu_resp.status_code == 200
    assert b"Margherita Classica" in menu_resp.data
    assert b"Spicy Diavola Pepperoni" in menu_resp.data

    # Veg-only filter hides non-veg pepperoni
    veg_resp = client.get(f"/restaurants/{forno['restaurant_id']}?veg=1")
    assert veg_resp.status_code == 200
    assert b"Margherita Classica" in veg_resp.data
    assert b"Spicy Diavola Pepperoni" not in veg_resp.data

    # Inactive restaurant returns 404 on public detail view
    repos.restaurants.update_restaurant(forno["restaurant_id"], {"is_active": False})
    assert client.get(f"/restaurants/{forno['restaurant_id']}").status_code == 404
    assert client.get("/restaurants/non-existent-id").status_code == 404


def test_cart_add_update_remove_and_pricing(client, repos):
    seed_sample_catalog(repos)
    forno = next(r for r in repos.restaurants.list_restaurants() if r["name"] == "Forno & Basil")
    items = repos.food_items.list_food_items(restaurant_id=forno["restaurant_id"])
    margherita = next(i for i in items if i["name"] == "Margherita Classica")  # 15.50
    truffle = next(i for i in items if i["name"] == "Truffle Mushroom Bianca")  # 18.25

    # Add 1 Margherita ($15.50 -> delivery 2.99, tax 0.78, total 19.27)
    add_resp = client.post("/api/cart/add", json={"item_id": margherita["item_id"], "quantity": 1})
    assert add_resp.status_code == 200
    cart = add_resp.get_json()["cart"]
    assert cart["item_count"] == 1
    assert cart["subtotal"] == 15.50
    assert cart["delivery_fee"] == 2.99
    assert cart["tax"] == 0.78
    assert cart["total_amount"] == 19.27

    # Update quantity to 3 ($46.50 >= $35 threshold -> FREE delivery!)
    upd_resp = client.post("/api/cart/update", json={"item_id": margherita["item_id"], "quantity": 3})
    assert upd_resp.status_code == 200
    cart = upd_resp.get_json()["cart"]
    assert cart["item_count"] == 3
    assert cart["subtotal"] == 46.50
    assert cart["delivery_fee"] == 0.0
    assert cart["tax"] == 2.33
    assert cart["total_amount"] == 48.83

    # Add second dish from same restaurant
    client.post("/api/cart/add", json={"item_id": truffle["item_id"], "quantity": 1})
    cart_page = client.get("/cart")
    assert cart_page.status_code == 200
    assert b"Margherita Classica" in cart_page.data
    assert b"Truffle Mushroom Bianca" in cart_page.data

    # Server-side price protection: DB price change reflects in cart summary
    repos.food_items.update_food_item(truffle["item_id"], {"price": 20.00})
    live_cart = client.get("/api/cart").get_json()["cart"]
    truffle_line = next(i for i in live_cart["items"] if i["item_id"] == truffle["item_id"])
    assert truffle_line["unit_price"] == 20.00

    # Remove single item
    rem_resp = client.post("/api/cart/remove", json={"item_id": truffle["item_id"]})
    assert rem_resp.status_code == 200
    assert rem_resp.get_json()["cart"]["item_count"] == 3

    # Quantity 0 removes item cleanly
    zero_resp = client.post("/api/cart/update", json={"item_id": margherita["item_id"], "quantity": 0})
    assert zero_resp.status_code == 200
    assert zero_resp.get_json()["cart"]["item_count"] == 0


def test_cart_conflict_and_validation(client, repos):
    seed_sample_catalog(repos)
    forno = next(r for r in repos.restaurants.list_restaurants() if r["name"] == "Forno & Basil")
    iron = next(r for r in repos.restaurants.list_restaurants() if r["name"] == "Iron Grill Smashhouse")

    pizza = repos.food_items.list_food_items(restaurant_id=forno["restaurant_id"])[0]
    burger = repos.food_items.list_food_items(restaurant_id=iron["restaurant_id"])[0]

    assert client.post("/api/cart/add", json={"item_id": pizza["item_id"], "quantity": 1}).status_code == 200

    # Different restaurant returns 409 Conflict
    conflict_resp = client.post("/api/cart/add", json={"item_id": burger["item_id"], "quantity": 1})
    assert conflict_resp.status_code == 409
    assert conflict_resp.get_json()["conflict"] is True

    # Replacing cart clears pizza and adds burger
    replace_resp = client.post(
        "/api/cart/add",
        json={"item_id": burger["item_id"], "quantity": 2, "replace_cart": True},
    )
    assert replace_resp.status_code == 200
    cart = replace_resp.get_json()["cart"]
    assert cart["restaurant"]["restaurant_id"] == iron["restaurant_id"]
    assert cart["item_count"] == 2

    # Invalid quantity rejected
    assert client.post("/api/cart/add", json={"item_id": burger["item_id"], "quantity": 0}).status_code == 400
    assert client.post("/api/cart/add", json={"item_id": burger["item_id"], "quantity": 99}).status_code == 400

    # Unavailable item rejected
    repos.food_items.update_food_item(burger["item_id"], {"is_available": False})
    assert client.post("/api/cart/add", json={"item_id": burger["item_id"], "quantity": 1}).status_code == 400

    # Clear cart endpoint
    clear_resp = client.post("/api/cart/clear")
    assert clear_resp.status_code == 200
    assert clear_resp.get_json()["cart"]["item_count"] == 0


def test_cart_api_enforces_csrf(tmp_path):
    class CsrfTestConfig(TestingConfig):
        WTF_CSRF_ENABLED = True
        LOCAL_DB_PATH = str(tmp_path / "cart_csrf.db")

    csrf_app = create_app(CsrfTestConfig)
    repos = csrf_app.extensions["repos"]
    seed_sample_catalog(repos)
    item = repos.food_items.list_food_items()[0]

    csrf_client = csrf_app.test_client()

    # Without X-CSRFToken fails 400
    assert csrf_client.post("/api/cart/add", json={"item_id": item["item_id"]}).status_code == 400

    # Extract meta CSRF token from page
    home = csrf_client.get("/restaurants")
    match = re.search(rb'<meta name="csrf-token" content="([^"]+)"', home.data)
    assert match is not None
    token = match.group(1).decode("utf-8")

    ok_resp = csrf_client.post(
        "/api/cart/add",
        json={"item_id": item["item_id"], "quantity": 1},
        headers={"X-CSRFToken": token},
    )
    assert ok_resp.status_code == 200
