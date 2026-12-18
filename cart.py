"""Shopping cart page and JSON API endpoints."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, current_app, jsonify, render_template, request, session

from app.services.cart_service import (
    CartConflictError,
    CartError,
    add_to_cart,
    apply_coupon_to_cart,
    build_cart_summary,
    clear_cart,
    remove_from_cart,
    update_cart_item_quantity,
)

cart_bp = Blueprint("cart", __name__)


def _parse_payload() -> dict[str, Any]:
    data = request.get_json(silent=True)
    if isinstance(data, dict):
        return data
    return dict(request.form)


def _current_summary() -> dict[str, Any]:
    repos = current_app.extensions["repos"]
    return build_cart_summary(
        session,
        repos.restaurants,
        repos.food_items,
        current_app.config,
        settings_repo=repos.settings,
        coupon_repo=repos.coupons,
    )


@cart_bp.get("/cart")
def view_cart():
    """Render the interactive shopping cart page."""
    summary = _current_summary()
    return render_template("orders/cart.html", cart=summary)


@cart_bp.get("/api/cart")
def api_get_cart():
    """Return current live cart state as JSON."""
    return jsonify({"cart": _current_summary()}), 200


@cart_bp.post("/api/cart/add")
def api_add_to_cart():
    """Add a dish to the cart, reporting restaurant conflicts cleanly."""
    payload = _parse_payload()
    item_id = str(payload.get("item_id", "")).strip()
    if not item_id:
        return jsonify({"error": "Dish identifier (item_id) is required."}), 400

    quantity = payload.get("quantity", 1)
    replace_cart = (
        str(payload.get("replace_cart", "")).lower() in {"1", "true", "yes"}
        or payload.get("replace_cart") is True
    )

    repos = current_app.extensions["repos"]
    try:
        add_to_cart(
            session,
            repos.restaurants,
            repos.food_items,
            item_id=item_id,
            quantity=quantity,
            replace_cart=replace_cart,
        )
        summary = _current_summary()
        return jsonify({"message": "Added to cart.", "cart": summary}), 200
    except CartConflictError as exc:
        return (
            jsonify(
                {
                    "conflict": True,
                    "message": str(exc),
                    "current_restaurant": exc.current_restaurant_name,
                    "new_restaurant": exc.new_restaurant_name,
                }
            ),
            409,
        )
    except (CartError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400


@cart_bp.post("/api/cart/update")
def api_update_cart():
    """Update item quantity in the session cart."""
    payload = _parse_payload()
    item_id = str(payload.get("item_id", "")).strip()
    if not item_id:
        return jsonify({"error": "Dish identifier (item_id) is required."}), 400

    try:
        update_cart_item_quantity(
            session,
            item_id=item_id,
            quantity=payload.get("quantity"),
        )
        summary = _current_summary()
        return jsonify({"message": "Cart updated.", "cart": summary}), 200
    except (CartError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400


@cart_bp.post("/api/cart/remove")
def api_remove_from_cart():
    """Remove an item from the cart."""
    payload = _parse_payload()
    item_id = str(payload.get("item_id", "")).strip()
    if not item_id:
        return jsonify({"error": "Dish identifier (item_id) is required."}), 400

    remove_from_cart(session, item_id=item_id)
    summary = _current_summary()
    return jsonify({"message": "Item removed from cart.", "cart": summary}), 200


@cart_bp.post("/api/cart/coupon")
def api_apply_coupon():
    """Validate and apply or clear a promotional coupon code."""
    payload = _parse_payload()
    coupon_code = str(payload.get("coupon_code", "")).strip()
    repos = current_app.extensions["repos"]
    try:
        summary = apply_coupon_to_cart(
            session,
            repos.restaurants,
            repos.food_items,
            current_app.config,
            coupon_code=coupon_code,
            coupon_repo=repos.coupons,
            settings_repo=repos.settings,
        )
        msg = (
            f"Coupon {summary['coupon_code']} applied!"
            if summary.get("coupon_code")
            else "Coupon removed."
        )
        return jsonify({"message": msg, "cart": summary}), 200
    except CartError as exc:
        return jsonify({"error": str(exc)}), 400


@cart_bp.post("/api/cart/clear")
def api_clear_cart():
    """Clear all items from the session cart."""
    clear_cart(session)
    summary = _current_summary()
    return jsonify({"message": "Cart cleared.", "cart": summary}), 200
