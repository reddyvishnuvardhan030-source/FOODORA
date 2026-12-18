"""Platform financial settings, manageable food categories, and coupon discount logic."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Mapping

from app.repositories.base import CouponRepository, DuplicateKeyError, SettingsRepository
from app.utils.validators import (
    FOOD_CATEGORIES,
    validate_coupon_code,
    validate_non_negative_decimal,
    validate_price,
    validate_required_text,
)

PRICING_SETTING_KEY = "pricing"
CATEGORIES_SETTING_KEY = "categories"


def _money(val: Decimal) -> float:
    return float(val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def get_financial_settings(
    settings_repo: SettingsRepository | None, config: Mapping[str, Any]
) -> dict[str, float]:
    """Return active tax rate, delivery fee, and free-delivery threshold."""
    default_tax = float(config.get("TAX_RATE", 0.05))
    default_fee = float(config.get("DELIVERY_FEE", 2.99))
    default_thresh = float(config.get("FREE_DELIVERY_THRESHOLD", 35.00))
    inr_fee = float(config.get("INR_DELIVERY_FEE", 29.00))
    inr_thresh = float(config.get("INR_FREE_DELIVERY_THRESHOLD", 299.00))

    stored = settings_repo.get_setting(PRICING_SETTING_KEY) if settings_repo else None
    if not stored:
        return {
            "tax_rate": default_tax,
            "tax_percent": round(default_tax * 100, 2),
            "delivery_fee": default_fee,
            "free_delivery_threshold": default_thresh,
            "inr_delivery_fee": inr_fee,
            "inr_free_delivery_threshold": inr_thresh,
        }

    tax_rate = float(stored.get("tax_rate", default_tax))
    return {
        "tax_rate": tax_rate,
        "tax_percent": round(tax_rate * 100, 2),
        "delivery_fee": round(float(stored.get("delivery_fee", default_fee)), 2),
        "free_delivery_threshold": round(
            float(stored.get("free_delivery_threshold", default_thresh)), 2
        ),
        "inr_delivery_fee": round(float(stored.get("inr_delivery_fee", inr_fee)), 2),
        "inr_free_delivery_threshold": round(
            float(stored.get("inr_free_delivery_threshold", inr_thresh)), 2
        ),
    }


def update_financial_settings(
    settings_repo: SettingsRepository,
    *,
    tax_percent: str | float | int | None,
    delivery_fee: str | float | int | None,
    free_delivery_threshold: str | float | int | None,
) -> dict[str, float]:
    """Validate and save tax percentage, delivery fee, and free-delivery threshold."""
    clean_tax_pct = validate_non_negative_decimal(tax_percent, "Tax percentage", maximum=30.0)
    clean_fee = validate_non_negative_decimal(delivery_fee, "Delivery fee", maximum=100.0)
    clean_threshold = validate_non_negative_decimal(
        free_delivery_threshold, "Free delivery threshold", maximum=500.0
    )

    tax_rate = float((Decimal(str(clean_tax_pct)) / Decimal("100")).quantize(Decimal("0.0001")))
    payload = {
        "tax_rate": tax_rate,
        "delivery_fee": clean_fee,
        "free_delivery_threshold": clean_threshold,
    }
    settings_repo.put_setting(PRICING_SETTING_KEY, payload)
    return {
        "tax_rate": tax_rate,
        "tax_percent": clean_tax_pct,
        "delivery_fee": clean_fee,
        "free_delivery_threshold": clean_threshold,
    }


def get_food_categories(settings_repo: SettingsRepository | None) -> list[str]:
    """Return active manageable food categories."""
    stored = settings_repo.get_setting(CATEGORIES_SETTING_KEY) if settings_repo else None
    if stored and isinstance(stored.get("items"), list) and stored["items"]:
        return [str(c) for c in stored["items"] if str(c).strip()]
    return list(FOOD_CATEGORIES)


def add_food_category(settings_repo: SettingsRepository, name: str | None) -> list[str]:
    """Add a new unique food category."""
    clean = validate_required_text(name, "Category name", min_len=2, max_len=40)
    current = get_food_categories(settings_repo)
    if any(c.lower() == clean.lower() for c in current):
        raise ValueError(f"Category '{clean}' already exists.")
    updated = current + [clean]
    settings_repo.put_setting(CATEGORIES_SETTING_KEY, {"items": updated})
    return updated


def remove_food_category(settings_repo: SettingsRepository, name: str | None) -> list[str]:
    """Remove a food category while keeping at least one category available."""
    clean = (name or "").strip().lower()
    current = get_food_categories(settings_repo)
    updated = [c for c in current if c.lower() != clean]
    if len(updated) == len(current):
        raise ValueError("Category not found.")
    if not updated:
        raise ValueError("At least one food category must remain active.")
    settings_repo.put_setting(CATEGORIES_SETTING_KEY, {"items": updated})
    return updated


def create_coupon_admin(
    coupon_repo: CouponRepository,
    *,
    code: str | None,
    description: str | None,
    discount_type: str | None,
    discount_value: str | float | int | None,
    min_order_amount: str | float | int | None = 0.0,
    max_discount: str | float | int | None = 0.0,
    expires_at: str | None = "",
    is_active: bool = True,
) -> dict[str, Any]:
    """Validate and create a promotional coupon."""
    clean_code = validate_coupon_code(code)
    clean_type = (discount_type or "percent").strip().lower()
    if clean_type not in {"percent", "fixed"}:
        raise ValueError("Discount type must be 'percent' or 'fixed'.")

    clean_value = validate_price(discount_value, "Discount value")
    if clean_type == "percent" and clean_value > 90.0:
        raise ValueError("Percentage discount cannot exceed 90%.")

    clean_min = validate_non_negative_decimal(
        min_order_amount if str(min_order_amount or "").strip() else "0",
        "Minimum order amount",
        maximum=5000.0,
    )
    clean_max = validate_non_negative_decimal(
        max_discount if str(max_discount or "").strip() else "0",
        "Maximum discount cap",
        maximum=5000.0,
    )
    clean_exp = (expires_at or "").strip()
    if clean_exp:
        _parse_expiry_date(clean_exp)  # Validates format

    try:
        return coupon_repo.create_coupon(
            {
                "code": clean_code,
                "description": (description or "").strip()[:200],
                "discount_type": clean_type,
                "discount_value": clean_value,
                "min_order_amount": clean_min,
                "max_discount": clean_max,
                "expires_at": clean_exp,
                "is_active": bool(is_active),
            }
        )
    except DuplicateKeyError as exc:
        raise ValueError(str(exc)) from exc


def _parse_expiry_date(raw: str) -> datetime:
    cleaned = raw.strip()
    if len(cleaned) == 10:
        dt = datetime.fromisoformat(f"{cleaned}T23:59:59+00:00")
    else:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    return dt


def validate_and_compute_coupon_discount(
    coupon_repo: CouponRepository | None,
    code: str | None,
    subtotal_dec: Decimal,
) -> tuple[dict[str, Any] | None, Decimal, str | None]:
    """Validate a coupon code against subtotal and return (coupon, discount_decimal, error_msg)."""
    raw_code = (code or "").strip().upper()
    if not raw_code or coupon_repo is None:
        return None, Decimal("0.00"), None

    coupon = coupon_repo.get_coupon_by_code(raw_code)
    if coupon is None or not coupon.get("is_active", True):
        return None, Decimal("0.00"), f"Coupon '{raw_code}' is invalid or inactive."

    exp_str = str(coupon.get("expires_at", "")).strip()
    if exp_str:
        try:
            exp_dt = _parse_expiry_date(exp_str)
            if datetime.now(timezone.utc) > exp_dt:
                return None, Decimal("0.00"), f"Coupon '{raw_code}' has expired."
        except ValueError:
            pass

    min_order = Decimal(str(coupon.get("min_order_amount", 0.0)))
    if subtotal_dec < min_order:
        return (
            None,
            Decimal("0.00"),
            f"Coupon '{raw_code}' requires a minimum subtotal of ${min_order:.2f}.",
        )

    discount_val = Decimal(str(coupon.get("discount_value", 0.0)))
    if coupon.get("discount_type") == "percent":
        discount = (subtotal_dec * discount_val / Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        max_cap = Decimal(str(coupon.get("max_discount", 0.0)))
        if max_cap > Decimal("0.00") and discount > max_cap:
            discount = max_cap
    else:
        discount = discount_val

    discount = min(subtotal_dec, max(Decimal("0.00"), discount))
    return coupon, discount, None
