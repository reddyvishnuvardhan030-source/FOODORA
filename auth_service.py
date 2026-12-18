"""Authentication, 3-role RBAC user management, customer addresses, and favorites."""

from __future__ import annotations

import uuid
from typing import Any

from werkzeug.security import check_password_hash, generate_password_hash

from app.repositories.base import DuplicateEmailError, DuplicateKeyError, UserRepository
from app.utils.validators import (
    EMPLOYEE_ROLES,
    validate_email,
    validate_image_url,
    validate_optional_text,
    validate_password,
    validate_phone,
    validate_required_text,
)


class AuthenticationError(ValueError):
    """Raised on invalid credentials, inactive accounts, or unauthorized role access."""


def _verify_password_hash(stored_hash: Any, plaintext: str | None) -> bool:
    """Verify a plaintext password safely against a stored Werkzeug password hash."""
    if not plaintext or not isinstance(stored_hash, str) or not stored_hash:
        return False
    try:
        return bool(check_password_hash(stored_hash, plaintext))
    except ValueError:
        return False


def sanitize_user(user: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a copy of a user record with password_hash stripped."""
    if user is None:
        return None
    return {
        "user_id": user["user_id"],
        "email": user["email"],
        "full_name": user["full_name"],
        "phone": user.get("phone", ""),
        "address": user.get("address", ""),
        "role": user.get("role", "customer"),
        "profile_photo_url": user.get("profile_photo_url", ""),
        "saved_addresses": list(user.get("saved_addresses") or []),
        "favorite_restaurants": list(user.get("favorite_restaurants") or []),
        "favorite_items": list(user.get("favorite_items") or []),
        "is_active": bool(user.get("is_active", True)),
        "employee_id": user.get("employee_id", ""),
        "employee_role": user.get("employee_role", ""),
        "responsibilities": user.get("responsibilities", ""),
        "assigned_restaurant_id": user.get("assigned_restaurant_id", ""),
        "created_at": user.get("created_at", ""),
        "updated_at": user.get("updated_at", ""),
    }


def register_customer(
    user_repo: UserRepository,
    *,
    full_name: str | None,
    email: str | None,
    phone: str | None,
    address: str | None,
    password: str | None,
    confirm_password: str | None,
) -> dict[str, Any]:
    """Validate inputs, hash password securely, and create a customer account."""
    clean_name = validate_required_text(full_name, "Full name", min_len=2, max_len=100)
    clean_email = validate_email(email)
    clean_phone = validate_phone(phone)
    clean_address = validate_required_text(address, "Delivery address", min_len=5, max_len=300)
    clean_password = validate_password(password, min_len=8)

    if clean_password != (confirm_password or ""):
        raise ValueError("Password and confirmation password do not match.")

    try:
        created = user_repo.create_user(
            {
                "full_name": clean_name,
                "email": clean_email,
                "phone": clean_phone,
                "address": clean_address,
                "password_hash": generate_password_hash(clean_password),
                "role": "customer",
                "is_active": True,
            }
        )
    except DuplicateEmailError as exc:
        raise ValueError("An account with this email is already registered.") from exc

    return sanitize_user(created)  # type: ignore[return-value]


def authenticate_user(
    user_repo: UserRepository,
    *,
    email: str | None,
    password: str | None,
    required_role: str | None = None,
) -> dict[str, Any]:
    """Verify credentials, active account status, and optional role restriction."""
    try:
        clean_email = validate_email(email)
    except ValueError as exc:
        raise AuthenticationError("Invalid email or password.") from exc

    if not password:
        raise AuthenticationError("Invalid email or password.")

    user = user_repo.get_user_by_email(clean_email)
    if user is None or not _verify_password_hash(user.get("password_hash"), password):
        raise AuthenticationError("Invalid email or password.")

    if not user.get("is_active", True):
        raise AuthenticationError("This account has been deactivated. Contact an administrator.")

    if required_role and user.get("role") != required_role:
        raise AuthenticationError("Invalid credentials for this portal.")

    return sanitize_user(user)  # type: ignore[return-value]


def update_customer_profile(
    user_repo: UserRepository,
    user_id: str,
    *,
    full_name: str | None,
    phone: str | None,
    address: str | None,
    profile_photo_url: str | None = None,
) -> dict[str, Any]:
    """Validate and update customer profile details and default address."""
    clean_name = validate_required_text(full_name, "Full name", min_len=2, max_len=100)
    clean_phone = validate_phone(phone)
    clean_address = validate_required_text(address, "Delivery address", min_len=5, max_len=300)

    user = user_repo.get_user_by_id(user_id)
    if user is None:
        raise ValueError("User account not found.")

    saved_addresses = list(user.get("saved_addresses") or [])
    if saved_addresses:
        updated_default = False
        for entry in saved_addresses:
            if entry.get("is_default"):
                entry["address"] = clean_address
                updated_default = True
                break
        if not updated_default:
            saved_addresses[0]["address"] = clean_address
            saved_addresses[0]["is_default"] = True
    else:
        saved_addresses = [
            {
                "address_id": str(uuid.uuid4()),
                "label": "Home",
                "address": clean_address,
                "is_default": True,
            }
        ]

    updates: dict[str, Any] = {
        "full_name": clean_name,
        "phone": clean_phone,
        "address": clean_address,
        "saved_addresses": saved_addresses,
    }
    if profile_photo_url is not None:
        updates["profile_photo_url"] = validate_image_url(profile_photo_url)

    updated = user_repo.update_user(user_id, updates)
    if updated is None:
        raise ValueError("User account not found.")
    return sanitize_user(updated)  # type: ignore[return-value]


def add_customer_address(
    user_repo: UserRepository,
    user_id: str,
    *,
    label: str | None,
    address: str | None,
    make_default: bool = False,
) -> dict[str, Any]:
    """Add a saved delivery address to a customer's address book."""
    user = user_repo.get_user_by_id(user_id)
    if user is None:
        raise ValueError("User account not found.")

    clean_label = validate_required_text(label or "Saved Address", "Address label", min_len=2, max_len=40)
    clean_address = validate_required_text(address, "Delivery address", min_len=5, max_len=300)

    addresses = list(user.get("saved_addresses") or [])
    if make_default or not addresses:
        for entry in addresses:
            entry["is_default"] = False

    new_entry = {
        "address_id": str(uuid.uuid4()),
        "label": clean_label,
        "address": clean_address,
        "is_default": bool(make_default or not addresses),
    }
    addresses.append(new_entry)

    updates: dict[str, Any] = {"saved_addresses": addresses}
    if new_entry["is_default"]:
        updates["address"] = clean_address

    updated = user_repo.update_user(user_id, updates)
    return sanitize_user(updated)  # type: ignore[return-value]


def set_default_customer_address(
    user_repo: UserRepository, user_id: str, address_id: str
) -> dict[str, Any]:
    """Promote one saved address as default for checkout."""
    user = user_repo.get_user_by_id(user_id)
    if user is None:
        raise ValueError("User account not found.")

    addresses = list(user.get("saved_addresses") or [])
    matched_addr: str | None = None
    for entry in addresses:
        is_target = entry.get("address_id") == address_id
        entry["is_default"] = is_target
        if is_target:
            matched_addr = entry.get("address", "")

    if matched_addr is None:
        raise ValueError("Saved address not found.")

    updated = user_repo.update_user(
        user_id, {"saved_addresses": addresses, "address": matched_addr}
    )
    return sanitize_user(updated)  # type: ignore[return-value]


def delete_customer_address(
    user_repo: UserRepository, user_id: str, address_id: str
) -> dict[str, Any]:
    """Delete a saved address from the customer's address book."""
    user = user_repo.get_user_by_id(user_id)
    if user is None:
        raise ValueError("User account not found.")

    addresses = [e for e in (user.get("saved_addresses") or []) if e.get("address_id") != address_id]
    if addresses and not any(e.get("is_default") for e in addresses):
        addresses[0]["is_default"] = True

    default_addr = next((e["address"] for e in addresses if e.get("is_default")), user.get("address", ""))
    updated = user_repo.update_user(
        user_id, {"saved_addresses": addresses, "address": default_addr}
    )
    return sanitize_user(updated)  # type: ignore[return-value]


def update_customer_address(
    user_repo: UserRepository,
    user_id: str,
    address_id: str,
    *,
    label: str | None,
    address: str | None,
    make_default: bool = False,
) -> dict[str, Any]:
    """Edit an existing saved delivery address in the customer's address book."""
    user = user_repo.get_user_by_id(user_id)
    if user is None:
        raise ValueError("User account not found.")

    clean_label = validate_required_text(label or "Saved Address", "Address label", min_len=2, max_len=40)
    clean_address = validate_required_text(address, "Delivery address", min_len=5, max_len=300)

    addresses = list(user.get("saved_addresses") or [])
    target = next((e for e in addresses if e.get("address_id") == address_id), None)
    if target is None:
        raise ValueError("Saved address not found.")

    if make_default:
        for entry in addresses:
            entry["is_default"] = False
        target["is_default"] = True

    target["label"] = clean_label
    target["address"] = clean_address

    updates: dict[str, Any] = {"saved_addresses": addresses}
    if target.get("is_default"):
        updates["address"] = clean_address

    updated = user_repo.update_user(user_id, updates)
    return sanitize_user(updated)  # type: ignore[return-value]


def toggle_customer_favorite(
    user_repo: UserRepository,
    user_id: str,
    *,
    kind: str,
    target_id: str,
) -> tuple[bool, dict[str, Any]]:
    """Toggle a restaurant or food item in the customer's favorites list."""
    user = user_repo.get_user_by_id(user_id)
    if user is None:
        raise ValueError("User account not found.")

    field = "favorite_restaurants" if kind == "restaurant" else "favorite_items"
    current = [str(x) for x in (user.get(field) or [])]
    if target_id in current:
        current.remove(target_id)
        added = False
    else:
        current.append(target_id)
        added = True

    updated = user_repo.update_user(user_id, {field: current})
    return added, sanitize_user(updated)  # type: ignore[return-value]


def change_user_password(
    user_repo: UserRepository,
    user_id: str,
    *,
    current_password: str | None,
    new_password: str | None,
    confirm_password: str | None,
) -> None:
    """Verify current password and securely update password hash for any role."""
    user = user_repo.get_user_by_id(user_id)
    if user is None:
        raise ValueError("User account not found.")

    if not _verify_password_hash(user.get("password_hash"), current_password):
        raise AuthenticationError("Current password is incorrect.")

    clean_new = validate_password(new_password, min_len=8)
    if clean_new != (confirm_password or ""):
        raise ValueError("New password and confirmation password do not match.")
    if current_password == clean_new:
        raise ValueError("New password must differ from your current password.")

    user_repo.update_user(user_id, {"password_hash": generate_password_hash(clean_new)})


# Backward-compatible alias
change_customer_password = change_user_password


def create_employee_admin(
    user_repo: UserRepository,
    *,
    full_name: str | None,
    email: str | None,
    phone: str | None,
    employee_id: str | None,
    employee_role: str | None,
    responsibilities: str | None,
    assigned_restaurant_id: str | None,
    password: str | None,
    profile_photo_url: str = "",
    is_active: bool = True,
) -> dict[str, Any]:
    """Admin-only creation of an employee account."""
    clean_name = validate_required_text(full_name, "Full name", min_len=2, max_len=100)
    clean_email = validate_email(email)
    clean_phone = validate_phone(phone)
    clean_emp_id = validate_required_text(employee_id, "Employee ID", min_len=3, max_len=32).upper()
    clean_emp_role = (employee_role or "").strip()
    if clean_emp_role not in EMPLOYEE_ROLES:
        raise ValueError(f"Employee role must be one of: {', '.join(EMPLOYEE_ROLES)}.")

    clean_resp = validate_optional_text(responsibilities, max_len=300)
    clean_rest_id = (assigned_restaurant_id or "").strip()
    clean_password = validate_password(password, min_len=8)
    clean_photo = validate_image_url(profile_photo_url)

    try:
        created = user_repo.create_user(
            {
                "full_name": clean_name,
                "email": clean_email,
                "phone": clean_phone,
                "address": "Staff Account",
                "password_hash": generate_password_hash(clean_password),
                "role": "employee",
                "profile_photo_url": clean_photo,
                "is_active": bool(is_active),
                "employee_id": clean_emp_id,
                "employee_role": clean_emp_role,
                "responsibilities": clean_resp,
                "assigned_restaurant_id": clean_rest_id,
            }
        )
    except (DuplicateEmailError, DuplicateKeyError) as exc:
        raise ValueError(str(exc)) from exc

    return sanitize_user(created)  # type: ignore[return-value]


def update_employee_admin(
    user_repo: UserRepository,
    user_id: str,
    *,
    full_name: str | None,
    phone: str | None,
    employee_id: str | None,
    employee_role: str | None,
    responsibilities: str | None,
    assigned_restaurant_id: str | None,
    is_active: bool,
    profile_photo_url: str | None = None,
    new_password: str | None = None,
) -> dict[str, Any]:
    """Admin-only modification of employee assignment, role, contact, and status."""
    existing = user_repo.get_user_by_id(user_id)
    if existing is None or existing.get("role") != "employee":
        raise ValueError("Employee account not found.")

    clean_emp_role = (employee_role or "").strip()
    if clean_emp_role not in EMPLOYEE_ROLES:
        raise ValueError(f"Employee role must be one of: {', '.join(EMPLOYEE_ROLES)}.")

    updates: dict[str, Any] = {
        "full_name": validate_required_text(full_name, "Full name", min_len=2, max_len=100),
        "phone": validate_phone(phone),
        "employee_id": validate_required_text(employee_id, "Employee ID", min_len=3, max_len=32).upper(),
        "employee_role": clean_emp_role,
        "responsibilities": validate_optional_text(responsibilities, max_len=300),
        "assigned_restaurant_id": (assigned_restaurant_id or "").strip(),
        "is_active": bool(is_active),
    }
    if profile_photo_url is not None:
        updates["profile_photo_url"] = validate_image_url(profile_photo_url)
    if new_password and new_password.strip():
        updates["password_hash"] = generate_password_hash(validate_password(new_password, min_len=8))

    try:
        updated = user_repo.update_user(user_id, updates)
    except DuplicateKeyError as exc:
        raise ValueError(str(exc)) from exc
    if updated is None:
        raise ValueError("Employee account not found.")
    return sanitize_user(updated)  # type: ignore[return-value]


def update_employee_own_profile(
    user_repo: UserRepository,
    user_id: str,
    *,
    full_name: str | None,
    phone: str | None,
    profile_photo_url: str | None = None,
) -> dict[str, Any]:
    """Allow an employee to update only their own contact info and photo."""
    existing = user_repo.get_user_by_id(user_id)
    if existing is None or existing.get("role") != "employee":
        raise ValueError("Employee account not found.")

    updates: dict[str, Any] = {
        "full_name": validate_required_text(full_name, "Full name", min_len=2, max_len=100),
        "phone": validate_phone(phone),
    }
    if profile_photo_url is not None:
        updates["profile_photo_url"] = validate_image_url(profile_photo_url)
    updated = user_repo.update_user(user_id, updates)
    return sanitize_user(updated)  # type: ignore[return-value]


def toggle_user_active_admin(
    user_repo: UserRepository,
    target_user_id: str,
    *,
    is_active: bool,
    acting_admin_id: str,
) -> dict[str, Any]:
    """Activate or deactivate a customer or employee account."""
    if target_user_id == acting_admin_id:
        raise ValueError("You cannot deactivate your own active administrator session.")
    target = user_repo.get_user_by_id(target_user_id)
    if target is None:
        raise ValueError("User account not found.")
    updated = user_repo.update_user(target_user_id, {"is_active": bool(is_active)})
    return sanitize_user(updated)  # type: ignore[return-value]


def establish_user_session(session_obj: Any, user: dict[str, Any], remember: bool = False) -> None:
    """Safely populate Flask session identity keys while preserving guest cart."""
    for key in ("user_id", "user_name", "user_email", "user_role"):
        session_obj.pop(key, None)
    session_obj["user_id"] = user["user_id"]
    session_obj["user_name"] = user["full_name"]
    session_obj["user_email"] = user["email"]
    session_obj["user_role"] = user.get("role", "customer")
    session_obj.permanent = bool(remember)


def clear_user_session(session_obj: Any) -> None:
    """Clear all user identity and cart data on logout."""
    session_obj.clear()
