"""Phase 1 tests: app factory, health endpoint, validators, and SQLite repositories."""

from __future__ import annotations

import pytest
from werkzeug.security import generate_password_hash

from app.config import _resolve_secret_key
from app.repositories import build_repositories
from app.repositories.base import DuplicateEmailError, RepositoryError
from app.utils.validators import (
    validate_email,
    validate_image_url,
    validate_password,
    validate_phone,
    validate_positive_int,
    validate_price,
)


def test_health_endpoint_and_security_headers(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "healthy"
    assert data["storage"]["backend"] == "local_sqlite"
    assert data["storage"]["status"] == "ok"
    assert data["notifications"]["sns_enabled"] is False
    assert data["notifications"]["provider"] == "disabled"

    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "SAMEORIGIN"


def test_index_route_renders(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"Savorya" in resp.data
    assert b"Next-Gen Cloud Food Delivery" in resp.data


def test_error_handlers_html_and_json(client):
    html_resp = client.get("/nonexistent-page", headers={"Accept": "text/html"})
    assert html_resp.status_code == 404
    assert b"404" in html_resp.data

    json_resp = client.get("/api/nonexistent-endpoint")
    assert json_resp.status_code == 404
    assert json_resp.get_json()["error"]


def test_user_repository_crud_and_duplicate_email(repos):
    user = repos.users.create_user(
        {
            "email": "Alice@Example.com",
            "full_name": "Alice Doe",
            "phone": "+1 555-0100",
            "address": "123 Market St",
            "password_hash": generate_password_hash("StrongPass123"),
            "role": "customer",
        }
    )
    assert user["email"] == "alice@example.com"

    fetched = repos.users.get_user_by_email("ALICE@example.com")
    assert fetched is not None
    assert fetched["user_id"] == user["user_id"]

    updated = repos.users.update_user(user["user_id"], {"full_name": "Alice Smith", "user_id": "hacked"})
    assert updated is not None
    assert updated["full_name"] == "Alice Smith"
    assert updated["user_id"] == user["user_id"]

    with pytest.raises(DuplicateEmailError):
        repos.users.create_user(
            {
                "email": "alice@example.com",
                "full_name": "Duplicate",
                "password_hash": generate_password_hash("StrongPass123"),
            }
        )


def test_restaurant_and_food_item_repositories_with_cascade(repos):
    rest = repos.restaurants.create_restaurant(
        {
            "name": "Saffron Bistro",
            "cuisine": "Indian",
            "description": "Modern regional cuisine",
            "address": "42 Spice Ave",
            "phone": "555-0199",
            "delivery_time_mins": 25,
            "rating": 4.8,
            "is_active": True,
        }
    )
    inactive = repos.restaurants.create_restaurant(
        {"name": "Closed Diner", "cuisine": "Burgers", "is_active": False}
    )

    active_list = repos.restaurants.list_restaurants(active_only=True)
    assert [r["restaurant_id"] for r in active_list] == [rest["restaurant_id"]]
    assert len(repos.restaurants.list_restaurants(search="saffron")) == 1
    assert len(repos.restaurants.list_restaurants(cuisine="burgers")) == 1
    assert inactive["is_active"] is False

    item = repos.food_items.create_food_item(
        {
            "restaurant_id": rest["restaurant_id"],
            "name": "Paneer Tikka Bowl",
            "category": "Indian",
            "description": "Chargrilled cottage cheese over basmati rice",
            "price": 14.50,
            "is_veg": True,
            "is_available": True,
        }
    )
    assert item["price"] == 14.50
    assert item["is_veg"] is True

    items = repos.food_items.list_food_items(
        restaurant_id=rest["restaurant_id"], category="indian", available_only=True
    )
    assert len(items) == 1

    updated_item = repos.food_items.update_food_item(item["item_id"], {"price": 15.25, "is_available": False})
    assert updated_item is not None
    assert updated_item["price"] == 15.25
    assert updated_item["is_available"] is False

    # Deleting restaurant cascades to food items
    assert repos.restaurants.delete_restaurant(rest["restaurant_id"]) is True
    assert repos.food_items.get_food_item_by_id(item["item_id"]) is None


def test_food_item_rejects_missing_restaurant(repos):
    with pytest.raises(RepositoryError):
        repos.food_items.create_food_item(
            {
                "restaurant_id": "non-existent-rest-id",
                "name": "Ghost Burger",
                "category": "Burgers",
                "price": 9.99,
            }
        )


def test_order_repository_lifecycle(repos):
    order = repos.orders.create_order(
        {
            "user_id": "user-123",
            "customer_name": "Bob",
            "customer_phone": "555-1234",
            "delivery_address": "99 Elm St",
            "restaurant_id": "rest-1",
            "restaurant_name": "Saffron Bistro",
            "items": [
                {
                    "item_id": "item-1",
                    "name": "Paneer Tikka Bowl",
                    "unit_price": 14.50,
                    "quantity": 2,
                    "line_total": 29.00,
                }
            ],
            "subtotal": 29.00,
            "delivery_fee": 2.99,
            "tax": 1.45,
            "total_amount": 33.44,
            "status": "Pending",
            "status_history": [{"status": "Pending", "timestamp": "2026-01-01T00:00:00Z"}],
            "notification_log": [],
        }
    )

    fetched = repos.orders.get_order_by_id(order["order_id"])
    assert fetched is not None
    assert fetched["total_amount"] == 33.44
    assert len(fetched["items"]) == 1

    user_orders = repos.orders.list_orders_by_user("user-123")
    assert len(user_orders) == 1

    updated = repos.orders.update_order_status(
        order["order_id"],
        "Confirmed",
        status_history=[
            {"status": "Pending", "timestamp": "2026-01-01T00:00:00Z"},
            {"status": "Confirmed", "timestamp": "2026-01-01T00:05:00Z"},
        ],
        notification_log=[{"status": "Confirmed", "delivery": "disabled"}],
    )
    assert updated is not None
    assert updated["status"] == "Confirmed"
    assert len(updated["status_history"]) == 2
    assert updated["notification_log"][0]["delivery"] == "disabled"


def test_validators_and_config_guards(monkeypatch):
    assert validate_email("  User@Domain.COM ") == "user@domain.com"
    assert validate_phone("+1 (555) 123-4567") == "+1 (555) 123-4567"
    assert validate_password("SecurePass1!") == "SecurePass1!"
    assert validate_price("12.345") == 12.35
    assert validate_positive_int("3") == 3
    assert validate_image_url("/static/img/burger.png") == "/static/img/burger.png"

    with pytest.raises(ValueError):
        validate_email("not-an-email")
    with pytest.raises(ValueError):
        validate_price("-5")
    with pytest.raises(ValueError):
        validate_image_url("javascript:alert(1)")

    ddb_repos = build_repositories({"STORAGE_BACKEND": "dynamodb", "AWS_REGION": "us-east-1"})
    assert ddb_repos.backend_name == "dynamodb"
    with pytest.raises(ValueError):
        build_repositories({"STORAGE_BACKEND": "dynamodb", "AWS_REGION": ""})
    with pytest.raises(ValueError):
        build_repositories({"STORAGE_BACKEND": "invalid"})

    monkeypatch.setenv("FLASK_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", "replace-with-a-cryptographically-random-secret-key")
    with pytest.raises(RuntimeError):
        _resolve_secret_key()
