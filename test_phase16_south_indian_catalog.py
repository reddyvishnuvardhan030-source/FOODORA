"""Phase 16 tests: Comprehensive South Indian catalog, INR currency, filters, reviews, and DynamoDB parity."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from app import create_app
from app.config import TestingConfig
from app.repositories.dynamodb_repo import create_dynamodb_repositories
from app.services.seed_service import (
    SAMPLE_RESTAURANTS,
    bootstrap_first_deployment,
    seed_sample_catalog,
    seed_south_indian_catalog,
)
from app.services.settings_service import get_food_categories
from tests.test_phase6_aws import _FakeDynamoClient, _FakeDynamoResource

EXPECTED_SOUTH_INDIAN_MENU: dict[str, list[str]] = {
    "Breakfast & Tiffins": [
        "Idli",
        "Masala Dosa",
        "Plain Dosa",
        "Pesarattu",
        "Upma",
        "Pongal",
        "Mysore Bonda",
        "Medu Vada",
        "Punugulu",
    ],
    "Andhra Specials": [
        "Andhra Meals",
        "Rayalaseema Ragi Sangati",
        "Gongura Chicken",
        "Andhra Chicken Curry",
        "Gutti Vankaya",
        "Pappu Charu",
        "Pulihora",
        "Ulavacharu",
    ],
    "Biryani": [
        "Hyderabadi Chicken Biryani",
        "Andhra Chicken Biryani",
        "Mutton Biryani",
        "Egg Biryani",
        "Veg Biryani",
    ],
    "South Indian Rice": [
        "Lemon Rice",
        "Curd Rice",
        "Tomato Rice",
        "Sambar Rice",
        "Tamarind Rice",
    ],
    "Snacks": [
        "Mirchi Bajji",
        "Onion Pakoda",
        "Gobi 65",
        "Chicken 65",
        "Punugulu",
    ],
    "Tamil Nadu Specials": [
        "Chettinad Chicken",
        "Sambar Idli",
        "Kothu Parotta",
        "Pongal",
    ],
    "Kerala Specials": [
        "Kerala Parotta",
        "Appam",
        "Puttu",
        "Kerala Fish Curry",
    ],
    "Karnataka Specials": [
        "Bisi Bele Bath",
        "Ragi Mudde",
        "Mysore Masala Dosa",
        "Maddur Vada",
    ],
    "Desserts": [
        "Payasam",
        "Pootharekulu",
        "Double Ka Meetha",
        "Mysore Pak",
    ],
}


def test_all_south_indian_categories_dishes_inr_and_local_images(repos):
    summary = seed_sample_catalog(repos)
    assert summary["restaurants_created"] == 12
    assert summary["items_created"] == 70

    categories = get_food_categories(repos.settings)
    for cat in EXPECTED_SOUTH_INDIAN_MENU:
        assert cat in categories

    all_items = repos.food_items.list_food_items()
    rest_map = {r["restaurant_id"]: r for r in repos.restaurants.list_restaurants()}
    project_static = Path(__file__).resolve().parent.parent / "app" / "static"

    for cat, dish_names in EXPECTED_SOUTH_INDIAN_MENU.items():
        cat_items = [i for i in all_items if i["category"] == cat and i["currency"] == "INR"]
        found_names = {i["name"] for i in cat_items}
        for dish_name in dish_names:
            assert dish_name in found_names, f"Missing '{dish_name}' under '{cat}'"

        for item in cat_items:
            assert item["price"] > 0
            assert item["is_available"] is True
            assert item["prep_time_mins"] >= 10
            assert item["description"]
            assert isinstance(item["is_veg"], bool)
            assert item["restaurant_id"] in rest_map
            # Must NOT fabricate ratings without actual review data
            assert item["review_count"] == 0
            assert item["rating"] is None
            # Local high-quality photo must exist on disk
            img_url = item["image_url"]
            assert img_url.startswith("/static/img/south_indian/")
            rel = img_url.removeprefix("/static/")
            assert (project_static / rel).is_file(), f"Missing asset file: {rel}"


def test_south_indian_search_category_diet_filters_cart_checkout_inr_and_reviews(client, repos):
    seed_sample_catalog(repos)

    # Category filter across storefront shows matching dishes with INR symbol (₹) and restaurant name
    andhra_resp = client.get("/restaurants?category=Andhra+Specials")
    assert andhra_resp.status_code == 200
    andhra_html = andhra_resp.get_data(as_text=True)
    assert "Godavari &amp; Rayalaseema Kitchen" in andhra_html
    assert "Gongura Chicken" in andhra_html
    assert "₹310.00" in andhra_html

    # Veg vs Non-Veg filter works across /restaurants
    veg_biryani_resp = client.get("/restaurants?category=Biryani&diet=veg")
    assert veg_biryani_resp.status_code == 200
    veg_html = veg_biryani_resp.get_data(as_text=True)
    assert "Veg Biryani" in veg_html
    assert "Hyderabadi Chicken Biryani" not in veg_html

    nonveg_biryani_resp = client.get("/restaurants?category=Biryani&diet=nonveg")
    assert nonveg_biryani_resp.status_code == 200
    nonveg_html = nonveg_biryani_resp.get_data(as_text=True)
    assert "Hyderabadi Chicken Biryani" in nonveg_html
    assert "Veg Biryani" not in nonveg_html

    # Restaurant detail supports both Veg and Non-Veg filter & dish search
    tiffin_rest = next(
        r for r in repos.restaurants.list_restaurants() if r["name"] == "Dakshin Tiffin Express"
    )
    menu_search = client.get(f"/restaurants/{tiffin_rest['restaurant_id']}?q=Pesarattu")
    assert menu_search.status_code == 200
    assert b"Pesarattu" in menu_search.data
    assert b"Idli" not in menu_search.data

    madras_rest = next(
        r for r in repos.restaurants.list_restaurants() if r["name"] == "Madras & Coastal Curry House"
    )
    madras_nonveg = client.get(f"/restaurants/{madras_rest['restaurant_id']}?diet=nonveg")
    assert madras_nonveg.status_code == 200
    assert b"Chettinad Chicken" in madras_nonveg.data
    assert b"Kerala Fish Curry" in madras_nonveg.data
    assert b"Kerala Parotta" not in madras_nonveg.data

    # Register customer -> verify dish review updates rating from real data -> Add INR items -> Cart -> Checkout COD
    client.post(
        "/auth/register",
        data={
            "full_name": "Lakshmi Narayana",
            "email": "lakshmi.inr@example.com",
            "phone": "+91 9848012345",
            "address": "12 Madhapur Main Rd, Hyderabad",
            "password": "StrongPassword123!",
            "confirm_password": "StrongPassword123!",
        },
    )

    idli = next(
        i
        for i in repos.food_items.list_food_items(restaurant_id=tiffin_rest["restaurant_id"])
        if i["name"] == "Idli"
    )
    masala_dosa = next(
        i
        for i in repos.food_items.list_food_items(restaurant_id=tiffin_rest["restaurant_id"])
        if i["name"] == "Masala Dosa"
    )

    # Submitting a real review updates rating & review_count and shows on menu
    rev_resp = client.post(
        f"/restaurants/{tiffin_rest['restaurant_id']}/dishes/{idli['item_id']}/review",
        data={"rating": "5", "comment": "Super soft idlis and hot sambar!"},
        follow_redirects=True,
    )
    assert rev_resp.status_code == 200
    reviewed_idli = repos.food_items.get_food_item_by_id(idli["item_id"])
    assert reviewed_idli["review_count"] == 1
    assert reviewed_idli["rating"] == 5.0
    assert b"5.0 (1)" in rev_resp.data

    # Cart calculations in INR: Idli (65) * 1 = 65 -> < 299 INR threshold -> INR delivery fee 29.00, 5% tax 3.25 -> 97.25
    add_res = client.post("/api/cart/add", json={"item_id": idli["item_id"], "quantity": 1})
    assert add_res.status_code == 200
    cart1 = add_res.get_json()["cart"]
    assert cart1["currency"] == "INR"
    assert cart1["subtotal"] == 65.00
    assert cart1["delivery_fee"] == 29.00
    assert cart1["tax"] == 3.25
    assert cart1["total_amount"] == 97.25

    # Add 2 Masala Dosa (120 * 2 = 240) -> subtotal 305.00 >= 299 INR threshold -> FREE delivery!
    upd_res = client.post("/api/cart/add", json={"item_id": masala_dosa["item_id"], "quantity": 2})
    assert upd_res.status_code == 200
    cart2 = upd_res.get_json()["cart"]
    assert cart2["subtotal"] == 305.00
    assert cart2["delivery_fee"] == 0.00
    assert cart2["tax"] == 15.25
    assert cart2["total_amount"] == 320.25

    # Checkout renders ₹320.25 and COD order preserves INR across Order, Receipt HTML, and PDF
    co_get = client.get("/checkout")
    assert "₹320.25" in co_get.get_data(as_text=True)

    co_post = client.post(
        "/checkout",
        data={
            "customer_name": "Lakshmi Narayana",
            "customer_phone": "+91 9848012345",
            "delivery_address": "12 Madhapur Main Rd, Hyderabad",
            "payment_method": "Cash on Delivery",
            "notes": "Extra coconut chutney please",
        },
        follow_redirects=False,
    )
    assert co_post.status_code == 302
    order_id = co_post.headers["Location"].rsplit("/", 1)[-1]
    order = repos.orders.get_order_by_id(order_id)
    assert order is not None and order["currency"] == "INR"

    pay = repos.payments.get_payment_by_order_id(order_id)
    assert pay is not None and pay["currency"] == "INR"

    rcp_html = client.get(f"/orders/{order_id}/receipt").get_data(as_text=True)
    assert "₹320.25" in rcp_html

    pdf_resp = client.get(f"/orders/{order_id}/receipt.pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.data.startswith(b"%PDF-1.4")


def test_south_indian_catalog_dynamodb_parity_and_legacy_db_upgrade(tmp_path):
    fake_res = _FakeDynamoResource(page_size=25)
    fake_client = _FakeDynamoClient()

    class DdbCatalogConfig(TestingConfig):
        STORAGE_BACKEND = "dynamodb"
        AWS_REGION = "us-east-1"
        LOCAL_DB_PATH = str(tmp_path / "unused.db")

    with patch(
        "app.build_repositories",
        side_effect=lambda cfg: create_dynamodb_repositories(cfg, resource=fake_res, client=fake_client),
    ):
        app = create_app(DdbCatalogConfig)

    repos = app.extensions["repos"]

    # Simulate legacy already-seeded DB containing only 1 restaurant & old initial_seed marker
    repos.restaurants.create_restaurant(
        {
            "name": SAMPLE_RESTAURANTS[0]["name"],
            "cuisine": SAMPLE_RESTAURANTS[0]["cuisine"],
            "description": SAMPLE_RESTAURANTS[0]["description"],
            "image_url": SAMPLE_RESTAURANTS[0]["image_url"],
            "address": SAMPLE_RESTAURANTS[0]["address"],
            "phone": SAMPLE_RESTAURANTS[0]["phone"],
            "delivery_time_mins": 22,
            "rating": 4.9,
        }
    )
    repos.settings.put_setting("initial_seed", {"completed": True, "seeded_at": "2026-01-01T00:00:00Z"})

    # Upgrading bootstrap adds all 6 South Indian restaurants + 48 items once
    up = bootstrap_first_deployment(repos, app.config)
    assert up["already_seeded"] is False
    assert up["restaurants_created"] == 6
    assert up["items_created"] == 48

    # Reviews & INR round-trip cleanly on DynamoDB adapter
    biryani = next(
        i for i in repos.food_items.list_food_items() if i["name"] == "Hyderabadi Chicken Biryani"
    )
    assert biryani["currency"] == "INR"
    assert biryani["review_count"] == 0
    assert biryani["rating"] is None

    # Idempotent second upgrade adds nothing
    up2 = bootstrap_first_deployment(repos, app.config)
    assert up2["already_seeded"] is True
    assert up2["restaurants_created"] == 0
    assert seed_south_indian_catalog(repos)["items_created"] == 0
