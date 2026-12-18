"""Input validation and domain constants."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlparse

FULFILLMENT_WORKFLOW: tuple[str, ...] = (
    "Placed",
    "Confirmed",
    "Preparing",
    "Ready for Pickup",
    "Partner Assigned",
    "Picked Up",
    "Out for Delivery",
    "Delivered",
)

ORDER_STATUSES: tuple[str, ...] = (
    "Placed",
    "Confirmed",
    "Preparing",
    "Ready for Pickup",
    "Partner Assigned",
    "Picked Up",
    "Out for Delivery",
    "Delivered",
    "Cancelled",
    "Pending Payment",
    "Payment Failed",
    "Refund Pending",
    "Refunded",
)

# Includes legacy "Pending" for backward compatibility with earlier records
ALL_SUPPORTED_ORDER_STATUSES: tuple[str, ...] = ORDER_STATUSES + ("Pending",)

SNS_NOTIFICATION_STATUSES: tuple[str, ...] = (
    "Placed",
    "Pending",
    "Confirmed",
    "Ready for Pickup",
    "Out for Delivery",
    "Delivered",
    "Cancelled",
    "Refunded",
)

USER_ROLES: tuple[str, ...] = ("customer", "employee", "admin")

EMPLOYEE_ROLES: tuple[str, ...] = (
    "Kitchen Staff",
    "Kitchen Manager",
    "Order Dispatcher",
    "Delivery Courier",
)

PAYMENT_STATUSES: tuple[str, ...] = (
    "Pending",
    "Initiated",
    "Paid",
    "Failed",
    "Cancelled",
    "Refund Pending",
    "Refunded",
)

SOUTH_INDIAN_CATEGORIES: tuple[str, ...] = (
    "Breakfast & Tiffins",
    "Andhra Specials",
    "Biryani",
    "South Indian Rice",
    "Snacks",
    "Tamil Nadu Specials",
    "Kerala Specials",
    "Karnataka Specials",
    "Desserts",
)

FOOD_CATEGORIES: tuple[str, ...] = (
    "Breakfast & Tiffins",
    "Andhra Specials",
    "Biryani",
    "South Indian Rice",
    "Snacks",
    "Tamil Nadu Specials",
    "Kerala Specials",
    "Karnataka Specials",
    "Desserts",
    "Indian",
    "Pizza",
    "Burgers",
    "Asian",
    "Healthy Bowls",
    "Beverages",
    "Sides",
)

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_PHONE_RE = re.compile(r"^[0-9+\-\s()]{7,20}$")
_COUPON_RE = re.compile(r"^[A-Z0-9_-]{3,24}$")


def validate_required_text(
    value: str | None, field_name: str, min_len: int = 1, max_len: int = 200
) -> str:
    """Validate, strip control characters, and trim required string input."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value or "").strip()
    if len(cleaned) < min_len:
        raise ValueError(f"{field_name} must be at least {min_len} character(s).")
    if len(cleaned) > max_len:
        raise ValueError(f"{field_name} must not exceed {max_len} characters.")
    return cleaned


def validate_optional_text(value: str | None, max_len: int = 500) -> str:
    """Strip control characters and clamp optional text safely."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value or "").strip()
    return cleaned[:max_len]


def validate_email(email: str | None) -> str:
    """Normalize and validate an email address."""
    cleaned = (email or "").strip().lower()
    if not cleaned or len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
        raise ValueError("Please enter a valid email address.")
    return cleaned


def validate_phone(phone: str | None) -> str:
    """Validate a contact phone number."""
    cleaned = (phone or "").strip()
    if not _PHONE_RE.match(cleaned):
        raise ValueError("Please enter a valid phone number (7-20 digits/symbols).")
    return cleaned


def validate_password(password: str | None, min_len: int = 8) -> str:
    """Enforce baseline password length and presence."""
    if not password or len(password) < min_len:
        raise ValueError(f"Password must be at least {min_len} characters long.")
    if len(password) > 128:
        raise ValueError("Password must not exceed 128 characters.")
    return password


def validate_price(value: str | int | float | Decimal | None, field_name: str = "Price") -> float:
    """Parse and validate a positive monetary amount rounded to 2 decimal places."""
    if value is None or str(value).strip() == "":
        raise ValueError(f"{field_name} is required.")
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field_name} must be a valid number.") from exc
    if dec <= Decimal("0"):
        raise ValueError(f"{field_name} must be greater than zero.")
    if dec > Decimal("10000"):
        raise ValueError(f"{field_name} exceeds maximum allowed limit.")
    return float(dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def validate_non_negative_decimal(
    value: str | int | float | Decimal | None, field_name: str, maximum: float = 10000.0
) -> float:
    """Parse and validate a non-negative decimal amount."""
    if value is None or str(value).strip() == "":
        raise ValueError(f"{field_name} is required.")
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field_name} must be a valid number.") from exc
    if dec < Decimal("0"):
        raise ValueError(f"{field_name} cannot be negative.")
    if dec > Decimal(str(maximum)):
        raise ValueError(f"{field_name} exceeds maximum allowed limit ({maximum}).")
    return float(dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def validate_optional_discounted_price(
    regular_price: float, discounted_raw: str | int | float | Decimal | None
) -> float | None:
    """Parse optional sale price and ensure it is strictly below regular_price."""
    if discounted_raw is None or str(discounted_raw).strip() == "":
        return None
    disc = validate_price(discounted_raw, "Discounted price")
    if disc >= regular_price:
        raise ValueError("Discounted price must be lower than the regular price.")
    return disc


def validate_positive_int(
    value: str | int | None, field_name: str = "Quantity", minimum: int = 1, maximum: int = 100
) -> int:
    """Parse and validate an integer within bounds."""
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a valid whole number.") from exc
    if parsed < minimum or parsed > maximum:
        raise ValueError(f"{field_name} must be between {minimum} and {maximum}.")
    return parsed


def validate_coupon_code(code: str | None) -> str:
    """Normalize and validate an alphanumeric coupon code."""
    cleaned = (code or "").strip().upper()
    if not _COUPON_RE.match(cleaned):
        raise ValueError("Coupon code must be 3-24 uppercase letters, numbers, '-' or '_'.")
    return cleaned


def validate_image_url(url: str | None) -> str:
    """Allow empty string, internal /static/ or /uploads/ paths, or http/https URLs."""
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    if (cleaned.startswith("/static/") or cleaned.startswith("/uploads/")) and ".." not in cleaned:
        return cleaned
    parsed = urlparse(cleaned)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return cleaned
    raise ValueError("Image URL must be an http(s) URL, a /static/ path, or an /uploads/ path.")


def is_safe_redirect_url(target: str | None) -> bool:
    """Allow only relative internal redirect targets (prevents open redirects)."""
    if not target:
        return False
    cleaned = target.strip()
    if not cleaned.startswith("/") or cleaned.startswith("//"):
        return False
    parsed = urlparse(cleaned)
    return parsed.scheme == "" and parsed.netloc == ""
