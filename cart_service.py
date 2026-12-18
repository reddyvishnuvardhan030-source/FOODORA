"""Session-backed shopping cart with server-side price, coupon, tax, and fee calculation."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Mapping

from app.repositories.base import (
    CouponRepository,
    FoodItemRepository,
    RestaurantRepository,
    SettingsRepository,
)
from app.services.settings_service import (
    get_financial_settings,
    validate_and_compute_coupon_discount,
)
from app.utils.validators import validate_positive_int


class CartError(ValueError):
    """Base error raised for invalid cart operations."""


class CartConflictError(CartError):
    """Raised when adding an item from a different restaurant than the active cart."""

    def __init__(self, current_restaurant_name: str, new_restaurant_name: str) -> None:
        self.current_restaurant_name = current_restaurant_name
        self.new_restaurant_name = new_restaurant_name
        super().__init__(
            f"Your cart contains items from {current_restaurant_name}. "
            f"Clear it to start an order from {new_restaurant_name}?"
        )


def _money(dec: Decimal) -> float:
    return float(dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _get_raw_cart(session_obj: Any) -> dict[str, Any]:
    raw = session_obj.get("cart")
    if not isinstance(raw, dict):
        return {"restaurant_id": None, "items": [], "coupon_code": ""}
    items = raw.get("items")
    if not isinstance(items, list):
        items = []
    return {
        "restaurant_id": raw.get("restaurant_id"),
        "coupon_code": str(raw.get("coupon_code", "")).strip().upper(),
        "items": [
            {"item_id": str(entry["item_id"]), "quantity": int(entry["quantity"])}
            for entry in items
            if isinstance(entry, dict) and entry.get("item_id") and int(entry.get("quantity", 0)) > 0
        ],
    }


def _save_raw_cart(session_obj: Any, cart_data: dict[str, Any]) -> None:
    if not cart_data.get("items"):
        session_obj.pop("cart", None)
    else:
        session_obj["cart"] = cart_data
    session_obj.permanent = True
    session_obj.modified = True


def add_to_cart(
    session_obj: Any,
    restaurant_repo: RestaurantRepository,
    food_repo: FoodItemRepository,
    *,
    item_id: str,
    quantity: int | str = 1,
    replace_cart: bool = False,
) -> dict[str, Any]:
    """Add an available food item to the session cart, enforcing single-restaurant scope."""
    qty = validate_positive_int(quantity, "Quantity", minimum=1, maximum=20)
    item = food_repo.get_food_item_by_id(item_id)
    if item is None or not item.get("is_available", True):
        raise CartError("This dish is currently unavailable.")

    restaurant = restaurant_repo.get_restaurant_by_id(item["restaurant_id"])
    if restaurant is None or not restaurant.get("is_active", True):
        raise CartError("This restaurant is currently closed.")

    cart = _get_raw_cart(session_obj)
    existing_rest_id = cart.get("restaurant_id")

    if existing_rest_id and existing_rest_id != restaurant["restaurant_id"] and cart["items"]:
        if not replace_cart:
            old_rest = restaurant_repo.get_restaurant_by_id(existing_rest_id)
            old_name = old_rest["name"] if old_rest else "another restaurant"
            raise CartConflictError(old_name, restaurant["name"])
        cart = {"restaurant_id": restaurant["restaurant_id"], "items": [], "coupon_code": ""}

    cart["restaurant_id"] = restaurant["restaurant_id"]
    found = False
    for entry in cart["items"]:
        if entry["item_id"] == item_id:
            new_qty = entry["quantity"] + qty
            if new_qty > 20:
                raise CartError("Maximum 20 units per dish allowed in a single order.")
            entry["quantity"] = new_qty
            found = True
            break

    if not found:
        cart["items"].append({"item_id": item_id, "quantity": qty})

    _save_raw_cart(session_obj, cart)
    return cart


def update_cart_item_quantity(
    session_obj: Any,
    *,
    item_id: str,
    quantity: int | str,
) -> dict[str, Any]:
    """Set exact quantity (0 removes the item) in the session cart."""
    qty = validate_positive_int(quantity, "Quantity", minimum=0, maximum=20)
    cart = _get_raw_cart(session_obj)

    if qty == 0:
        cart["items"] = [e for e in cart["items"] if e["item_id"] != item_id]
    else:
        updated = False
        for entry in cart["items"]:
            if entry["item_id"] == item_id:
                entry["quantity"] = qty
                updated = True
                break
        if not updated:
            raise CartError("Item not found in cart.")

    if not cart["items"]:
        cart["restaurant_id"] = None
        cart["coupon_code"] = ""

    _save_raw_cart(session_obj, cart)
    return cart


def remove_from_cart(session_obj: Any, *, item_id: str) -> dict[str, Any]:
    """Remove an item from the session cart."""
    cart = _get_raw_cart(session_obj)
    cart["items"] = [e for e in cart["items"] if e["item_id"] != item_id]
    if not cart["items"]:
        cart["restaurant_id"] = None
        cart["coupon_code"] = ""
    _save_raw_cart(session_obj, cart)
    return cart


def apply_coupon_to_cart(
    session_obj: Any,
    restaurant_repo: RestaurantRepository,
    food_repo: FoodItemRepository,
    config: Mapping[str, Any],
    *,
    coupon_code: str | None,
    coupon_repo: CouponRepository,
    settings_repo: SettingsRepository | None = None,
) -> dict[str, Any]:
    """Validate and apply a promotional coupon code to the active cart."""
    cart = _get_raw_cart(session_obj)
    if not cart["items"]:
        raise CartError("Add items to your cart before applying a coupon.")

    clean_code = (coupon_code or "").strip().upper()
    if not clean_code:
        cart["coupon_code"] = ""
        _save_raw_cart(session_obj, cart)
        return build_cart_summary(
            session_obj, restaurant_repo, food_repo, config,
            settings_repo=settings_repo, coupon_repo=coupon_repo,
        )

    summary = build_cart_summary(
        session_obj, restaurant_repo, food_repo, config,
        settings_repo=settings_repo, coupon_repo=None,
    )
    _, _, err = validate_and_compute_coupon_discount(
        coupon_repo, clean_code, Decimal(str(summary["subtotal"]))
    )
    if err:
        raise CartError(err)

    cart["coupon_code"] = clean_code
    _save_raw_cart(session_obj, cart)
    return build_cart_summary(
        session_obj, restaurant_repo, food_repo, config,
        settings_repo=settings_repo, coupon_repo=coupon_repo,
    )


def clear_cart_coupon(session_obj: Any) -> None:
    """Remove any applied coupon from the session cart."""
    cart = _get_raw_cart(session_obj)
    if cart["items"]:
        cart["coupon_code"] = ""
        _save_raw_cart(session_obj, cart)


def clear_cart(session_obj: Any) -> None:
    """Empty the session cart."""
    session_obj.pop("cart", None)
    session_obj.modified = True


def build_cart_summary(
    session_obj: Any,
    restaurant_repo: RestaurantRepository,
    food_repo: FoodItemRepository,
    config: Mapping[str, Any],
    *,
    settings_repo: SettingsRepository | None = None,
    coupon_repo: CouponRepository | None = None,
) -> dict[str, Any]:
    """Resolve live item prices, discount coupon, tax, and delivery fee server-side."""
    cart = _get_raw_cart(session_obj)
    notices: list[str] = []
    fin = get_financial_settings(settings_repo, config)
    threshold_dec = Decimal(str(fin["free_delivery_threshold"]))

    empty_payload = {
        "restaurant": None,
        "items": [],
        "item_count": 0,
        "currency": "USD",
        "subtotal": 0.0,
        "discount_amount": 0.0,
        "coupon_code": "",
        "delivery_fee": 0.0,
        "tax": 0.0,
        "total_amount": 0.0,
        "free_delivery_threshold": _money(threshold_dec),
        "free_delivery_remaining": _money(threshold_dec),
        "notices": notices,
    }

    if not cart["items"] or not cart.get("restaurant_id"):
        return empty_payload

    restaurant = restaurant_repo.get_restaurant_by_id(cart["restaurant_id"])
    if restaurant is None or not restaurant.get("is_active", True):
        clear_cart(session_obj)
        notices.append("Your cart was cleared because the restaurant is no longer available.")
        empty_payload["notices"] = notices
        return empty_payload

    resolved_items: list[dict[str, Any]] = []
    valid_session_entries: list[dict[str, Any]] = []
    subtotal_dec = Decimal("0.00")
    total_qty = 0

    for entry in cart["items"]:
        item = food_repo.get_food_item_by_id(entry["item_id"])
        if item is None or not item.get("is_available", True):
            notices.append("An unavailable item was removed from your cart.")
            continue
        if item["restaurant_id"] != restaurant["restaurant_id"]:
            continue

        regular_price = Decimal(str(item["price"]))
        eff_price = Decimal(str(item.get("effective_price", item["price"])))
        qty = int(entry["quantity"])
        line_total_dec = eff_price * qty
        subtotal_dec += line_total_dec
        total_qty += qty

        valid_session_entries.append({"item_id": item["item_id"], "quantity": qty})
        resolved_items.append(
            {
                "item_id": item["item_id"],
                "name": item["name"],
                "category": item["category"],
                "image_url": item.get("image_url", ""),
                "is_veg": bool(item.get("is_veg", False)),
                "currency": str(item.get("currency") or restaurant.get("currency") or "USD").strip().upper(),
                "regular_price": _money(regular_price),
                "discounted_price": item.get("discounted_price"),
                "unit_price": _money(eff_price),
                "quantity": qty,
                "line_total": _money(line_total_dec),
            }
        )

    if len(valid_session_entries) != len(cart["items"]):
        _save_raw_cart(
            session_obj,
            {
                "restaurant_id": restaurant["restaurant_id"],
                "coupon_code": cart.get("coupon_code", ""),
                "items": valid_session_entries,
            },
        )

    if not resolved_items:
        empty_payload["notices"] = notices
        return empty_payload

    applied_coupon_code = cart.get("coupon_code", "")
    discount_dec = Decimal("0.00")
    if applied_coupon_code and coupon_repo is not None:
        coupon, discount_dec, coupon_err = validate_and_compute_coupon_discount(
            coupon_repo, applied_coupon_code, subtotal_dec
        )
        if coupon_err:
            notices.append(coupon_err)
            applied_coupon_code = ""
            clear_cart_coupon(session_obj)

    cart_currency = str(
        restaurant.get("currency")
        or (resolved_items[0].get("currency") if resolved_items else "USD")
        or "USD"
    ).strip().upper() or "USD"

    discounted_subtotal_dec = max(Decimal("0.00"), subtotal_dec - discount_dec)
    if cart_currency == "INR":
        threshold_dec = Decimal(str(fin.get("inr_free_delivery_threshold", 299.00)))
        base_delivery_dec = Decimal(str(fin.get("inr_delivery_fee", 29.00)))
    else:
        base_delivery_dec = Decimal(str(fin["delivery_fee"]))
    tax_rate_dec = Decimal(str(fin["tax_rate"]))

    delivery_fee_dec = Decimal("0.00") if subtotal_dec >= threshold_dec else base_delivery_dec
    tax_dec = (discounted_subtotal_dec * tax_rate_dec).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    total_dec = discounted_subtotal_dec + delivery_fee_dec + tax_dec
    remaining_dec = max(Decimal("0.00"), threshold_dec - subtotal_dec)

    return {
        "restaurant": restaurant,
        "items": resolved_items,
        "item_count": total_qty,
        "currency": cart_currency,
        "subtotal": _money(subtotal_dec),
        "discount_amount": _money(discount_dec),
        "coupon_code": applied_coupon_code,
        "delivery_fee": _money(delivery_fee_dec),
        "tax": _money(tax_dec),
        "total_amount": _money(total_dec),
        "free_delivery_threshold": _money(threshold_dec),
        "free_delivery_remaining": _money(remaining_dec),
        "notices": notices,
    }
