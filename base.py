"""Repository interfaces, domain exceptions, and container definitions."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted in ISO-8601."""
    return datetime.now(timezone.utc).isoformat()


class RepositoryError(Exception):
    """Base exception for storage backend failures."""


class DuplicateEmailError(RepositoryError):
    """Raised when creating a user with an already-registered email."""


class DuplicateKeyError(RepositoryError):
    """Raised when creating a record whose unique identifier/code already exists."""


class UserRepository(ABC):
    """Contract for user account persistence across customer, employee, and admin roles."""

    @abstractmethod
    def create_user(self, user_data: dict[str, Any]) -> dict[str, Any]:
        """Persist a new user and return the stored record."""

    @abstractmethod
    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        """Fetch a user by unique user_id."""

    @abstractmethod
    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        """Fetch a user by normalized email."""

    @abstractmethod
    def get_user_by_employee_id(self, employee_id: str) -> dict[str, Any] | None:
        """Fetch an employee by unique employee_id."""

    @abstractmethod
    def update_user(self, user_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        """Update permitted profile or administrative fields for a user."""

    @abstractmethod
    def list_users(self, role: str | None = None) -> list[dict[str, Any]]:
        """List registered users, optionally filtered by role."""


class RestaurantRepository(ABC):
    """Contract for restaurant catalog persistence."""

    @abstractmethod
    def create_restaurant(self, data: dict[str, Any]) -> dict[str, Any]:
        """Persist a new restaurant and return the stored record."""

    @abstractmethod
    def get_restaurant_by_id(self, restaurant_id: str) -> dict[str, Any] | None:
        """Fetch a restaurant by ID."""

    @abstractmethod
    def list_restaurants(
        self, active_only: bool = False, search: str = "", cuisine: str = ""
    ) -> list[dict[str, Any]]:
        """List restaurants with optional active, text search, and cuisine filters."""

    @abstractmethod
    def update_restaurant(self, restaurant_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        """Update restaurant fields and return the updated record."""

    @abstractmethod
    def delete_restaurant(self, restaurant_id: str) -> bool:
        """Delete a restaurant and return True if removed."""


class FoodItemRepository(ABC):
    """Contract for restaurant menu item persistence."""

    @abstractmethod
    def create_food_item(self, data: dict[str, Any]) -> dict[str, Any]:
        """Persist a new food item and return the stored record."""

    @abstractmethod
    def get_food_item_by_id(self, item_id: str) -> dict[str, Any] | None:
        """Fetch a food item by ID."""

    @abstractmethod
    def list_food_items(
        self,
        restaurant_id: str | None = None,
        category: str | None = None,
        available_only: bool = False,
        search: str = "",
    ) -> list[dict[str, Any]]:
        """List food items filtered by restaurant, category, availability, or search."""

    @abstractmethod
    def update_food_item(self, item_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        """Update a food item and return the updated record."""

    @abstractmethod
    def delete_food_item(self, item_id: str) -> bool:
        """Delete a food item and return True if removed."""

    @abstractmethod
    def delete_food_items_by_restaurant(self, restaurant_id: str) -> int:
        """Delete all menu items belonging to a restaurant and return count removed."""


class OrderRepository(ABC):
    """Contract for customer order persistence."""

    @abstractmethod
    def create_order(self, order_data: dict[str, Any]) -> dict[str, Any]:
        """Persist a new order and return the stored record."""

    @abstractmethod
    def get_order_by_id(self, order_id: str) -> dict[str, Any] | None:
        """Fetch an order by order_id."""

    @abstractmethod
    def list_orders_by_user(self, user_id: str) -> list[dict[str, Any]]:
        """List orders belonging to a user, newest first."""

    @abstractmethod
    def list_all_orders(self, status: str | None = None) -> list[dict[str, Any]]:
        """List all orders (optionally filtered by status), newest first."""

    @abstractmethod
    def update_order_status(
        self,
        order_id: str,
        new_status: str,
        status_history: list[dict[str, Any]],
        notification_log: list[dict[str, Any]] | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any] | None:
        """Update order status, status timeline, and notification audit log."""

    @abstractmethod
    def update_order_fields(self, order_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        """Update permitted payment/assignment/status fields on an order."""


class PaymentRepository(ABC):
    """Contract for payment transaction and refund persistence."""

    @abstractmethod
    def create_payment(self, data: dict[str, Any]) -> dict[str, Any]:
        """Persist a new payment transaction."""

    @abstractmethod
    def get_payment_by_id(self, payment_id: str) -> dict[str, Any] | None:
        """Fetch a payment transaction by payment_id."""

    @abstractmethod
    def get_payment_by_order_id(self, order_id: str) -> dict[str, Any] | None:
        """Fetch the latest payment transaction for an order."""

    @abstractmethod
    def list_payments_by_user(self, user_id: str) -> list[dict[str, Any]]:
        """List payment transactions for a customer, newest first."""

    @abstractmethod
    def list_all_payments(self, status: str | None = None) -> list[dict[str, Any]]:
        """List all payment transactions, newest first."""

    @abstractmethod
    def update_payment(self, payment_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        """Update verified payment status, gateway references, or refund state."""


class CouponRepository(ABC):
    """Contract for promotional discount/coupon codes."""

    @abstractmethod
    def create_coupon(self, data: dict[str, Any]) -> dict[str, Any]:
        """Persist a new coupon code."""

    @abstractmethod
    def get_coupon_by_code(self, code: str) -> dict[str, Any] | None:
        """Fetch coupon by normalized uppercase code."""

    @abstractmethod
    def list_coupons(self, active_only: bool = False) -> list[dict[str, Any]]:
        """List promotional coupons."""

    @abstractmethod
    def update_coupon(self, code: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        """Update coupon properties."""

    @abstractmethod
    def delete_coupon(self, code: str) -> bool:
        """Delete coupon by code."""


class AuditLogRepository(ABC):
    """Contract for administrative and operational audit logs."""

    @abstractmethod
    def create_audit_log(self, data: dict[str, Any]) -> dict[str, Any]:
        """Record an immutable audit log event."""

    @abstractmethod
    def list_audit_logs(
        self,
        limit: int = 100,
        actor_role: str | None = None,
        action: str | None = None,
    ) -> list[dict[str, Any]]:
        """List recent audit events newest first."""


class SettingsRepository(ABC):
    """Contract for persistent platform financial/category settings."""

    @abstractmethod
    def get_setting(self, setting_key: str) -> dict[str, Any] | None:
        """Fetch a setting document by key."""

    @abstractmethod
    def put_setting(self, setting_key: str, value: dict[str, Any]) -> dict[str, Any]:
        """Create or replace a setting document."""


@dataclass(frozen=True)
class RepositoryContainer:
    """Bundled repositories and health check for the active storage backend."""

    backend_name: str
    users: UserRepository
    restaurants: RestaurantRepository
    food_items: FoodItemRepository
    orders: OrderRepository
    payments: PaymentRepository
    coupons: CouponRepository
    audit_logs: AuditLogRepository
    settings: SettingsRepository
    health_check: Callable[[], dict[str, Any]]
