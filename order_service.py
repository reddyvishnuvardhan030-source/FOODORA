"""Order placement, workflow transitions, employee authorization, and history services."""

from __future__ import annotations

from typing import Any, Callable, Mapping

from app.repositories.base import OrderRepository, RepositoryContainer, utc_now_iso
from app.services.audit_service import record_audit_event
from app.services.cart_service import build_cart_summary, clear_cart
from app.services.tracking_service import ensure_order_tracking_data, sync_tracking_with_status
from app.services.payment_service import (
    PaymentError,
    initiate_payment,
    is_razorpay_configured,
    is_razorpay_method,
    is_sandbox_payment_enabled,
    mark_cod_payment_collected,
)
from app.utils.validators import (
    ALL_SUPPORTED_ORDER_STATUSES,
    FULFILLMENT_WORKFLOW,
    SNS_NOTIFICATION_STATUSES,
    validate_phone,
    validate_required_text,
)

PAYMENT_METHODS: tuple[str, ...] = (
    "Cash on Delivery",
    "Sandbox Online Payment (Test Gateway)",
    "Razorpay Online Payment",
    "UPI (Razorpay)",
    "Debit / Credit Card (Razorpay)",
    "Net Banking (Razorpay)",
)


def get_available_payment_methods(config: Mapping[str, Any]) -> tuple[str, ...]:
    """Return enabled customer payment methods (restricting mock sandbox out of production)."""
    methods: list[str] = []
    if is_razorpay_configured(config):
        methods.extend(
            [
                "UPI (Razorpay)",
                "Debit / Credit Card (Razorpay)",
                "Net Banking (Razorpay)",
                "Razorpay Online Payment",
            ]
        )
    methods.append("Cash on Delivery")
    if is_sandbox_payment_enabled(config):
        methods.append("Sandbox Online Payment (Test Gateway)")
    return tuple(methods)

FULFILLMENT_STEPS: tuple[str, ...] = FULFILLMENT_WORKFLOW

NotificationHook = Callable[[dict[str, Any], str], dict[str, Any]]

_TERMINAL_ORDER_STATUSES = {"Delivered", "Cancelled", "Refunded"}

# Granular employee role transition permissions enforced on backend
_EMPLOYEE_TRANSITIONS: dict[str, dict[str, set[str]]] = {
    "Kitchen Staff": {
        "Confirmed": {"Preparing"},
        "Preparing": {"Ready for Pickup"},
    },
    "Kitchen Manager": {
        "Placed": {"Confirmed", "Cancelled"},
        "Pending": {"Confirmed", "Cancelled"},
        "Confirmed": {"Preparing", "Cancelled"},
        "Preparing": {"Ready for Pickup"},
        "Ready for Pickup": {"Partner Assigned", "Out for Delivery"},
    },
    "Order Dispatcher": {
        "Placed": {"Confirmed", "Cancelled"},
        "Pending": {"Confirmed", "Cancelled"},
        "Confirmed": {"Preparing", "Cancelled"},
        "Preparing": {"Ready for Pickup"},
        "Ready for Pickup": {"Partner Assigned", "Picked Up", "Out for Delivery"},
        "Partner Assigned": {"Picked Up", "Out for Delivery"},
        "Picked Up": {"Out for Delivery", "Delivered"},
        "Out for Delivery": {"Delivered"},
    },
    "Delivery Courier": {
        "Ready for Pickup": {"Partner Assigned", "Picked Up", "Out for Delivery"},
        "Partner Assigned": {"Picked Up", "Out for Delivery"},
        "Picked Up": {"Out for Delivery", "Delivered"},
        "Out for Delivery": {"Delivered"},
    },
}


class OrderError(ValueError):
    """Raised when an order operation violates validation or state rules."""


class OrderAccessError(PermissionError):
    """Raised when a customer or employee accesses an unauthorized order."""


def _default_notification_entry(status: str, config: Mapping[str, Any]) -> dict[str, Any]:
    sns_enabled = bool(config.get("SNS_ENABLED", False))
    return {
        "event": status,
        "provider": "aws_sns" if sns_enabled else "disabled",
        "status": "skipped",
        "detail": "SNS notifications disabled in local configuration."
        if not sns_enabled
        else "SNS notifier hook not configured.",
        "timestamp": utc_now_iso(),
    }


def _dispatch_notification(
    order: dict[str, Any],
    status: str,
    config: Mapping[str, Any],
    notifier: NotificationHook | None,
) -> dict[str, Any] | None:
    if status not in SNS_NOTIFICATION_STATUSES:
        return None
    if notifier is not None:
        return notifier(order, status)
    return _default_notification_entry(status, config)


def place_order(
    repos: RepositoryContainer,
    session_obj: Any,
    config: Mapping[str, Any],
    *,
    user_id: str,
    customer_name: str | None,
    customer_phone: str | None,
    delivery_address: str | None,
    payment_method: str | None,
    notes: str | None = "",
    customer_email: str = "",
    notifier: NotificationHook | None = None,
    razorpay_client_factory: Callable[[str, str], Any] | None = None,
) -> dict[str, Any]:
    """Validate checkout inputs, calculate totals server-side, persist order & payment, clear cart."""
    summary = build_cart_summary(
        session_obj,
        repos.restaurants,
        repos.food_items,
        config,
        settings_repo=repos.settings,
        coupon_repo=repos.coupons,
    )
    if not summary["items"] or summary["restaurant"] is None:
        raise OrderError("Your cart is empty. Add items before placing an order.")

    clean_name = validate_required_text(customer_name, "Full name", min_len=2, max_len=100)
    clean_phone = validate_phone(customer_phone)
    clean_address = validate_required_text(
        delivery_address, "Delivery address", min_len=5, max_len=300
    )

    clean_payment = (payment_method or "").strip()
    if clean_payment not in PAYMENT_METHODS:
        raise OrderError("Please choose a valid payment method.")
    if is_razorpay_method(clean_payment) and not is_razorpay_configured(config):
        raise OrderError("Razorpay gateway is not configured with authorized credentials.")
    if (
        clean_payment == "Sandbox Online Payment (Test Gateway)"
        and not is_sandbox_payment_enabled(config)
    ):
        raise OrderError("Mock sandbox payment gateway is disabled in production mode.")

    clean_notes = (notes or "").strip()
    if len(clean_notes) > 400:
        raise OrderError("Delivery instructions must not exceed 400 characters.")

    now = utc_now_iso()
    restaurant = summary["restaurant"]
    is_cod = clean_payment == "Cash on Delivery"
    initial_status = "Placed" if is_cod else "Pending Payment"
    if is_cod:
        initial_note = "Order placed (Cash on Delivery). Waiting for restaurant confirmation."
    elif is_razorpay_method(clean_payment):
        initial_note = f"Order created ({clean_payment}); awaiting server-side Razorpay signature verification."
    else:
        initial_note = "Order created; awaiting server-side sandbox payment verification."

    order_payload: dict[str, Any] = {
        "user_id": user_id,
        "customer_name": clean_name,
        "customer_phone": clean_phone,
        "delivery_address": clean_address,
        "restaurant_id": restaurant["restaurant_id"],
        "restaurant_name": restaurant["name"],
        "items": summary["items"],
        "subtotal": summary["subtotal"],
        "discount_amount": summary.get("discount_amount", 0.0),
        "coupon_code": summary.get("coupon_code", ""),
        "delivery_fee": summary["delivery_fee"],
        "tax": summary["tax"],
        "total_amount": summary["total_amount"],
        "currency": summary.get("currency", restaurant.get("currency", "USD")),
        "payment_method": clean_payment,
        "payment_status": "Pending" if is_cod else "Initiated",
        "notes": clean_notes,
        "status": initial_status,
        "status_history": [
            {
                "status": initial_status,
                "timestamp": now,
                "note": initial_note,
                "actor_id": user_id,
                "actor_name": clean_name,
                "actor_role": "customer",
            }
        ],
        "notification_log": [],
        "created_at": now,
        "updated_at": now,
    }

    created = repos.orders.create_order(order_payload)
    ensure_order_tracking_data(repos, created, restaurant)

    if summary.get("coupon_code"):
        coupon = repos.coupons.get_coupon_by_code(summary["coupon_code"])
        if coupon is not None:
            repos.coupons.update_coupon(
                coupon["code"], {"usage_count": int(coupon.get("usage_count", 0)) + 1}
            )

    try:
        payment = initiate_payment(
            repos,
            config,
            order=created,
            customer_email=customer_email,
            razorpay_client_factory=razorpay_client_factory,
        )
    except PaymentError as exc:
        fail_history = list(created.get("status_history", []))
        fail_history.append(
            {
                "status": "Payment Failed",
                "timestamp": utc_now_iso(),
                "note": f"Gateway order creation failed: {exc}",
                "actor_id": user_id,
                "actor_name": clean_name,
                "actor_role": "customer",
            }
        )
        repos.orders.update_order_fields(
            created["order_id"],
            {
                "status": "Payment Failed",
                "payment_status": "Failed",
                "status_history": fail_history,
            },
        )
        raise OrderError(str(exc)) from exc
    clear_cart(session_obj)

    if is_cod:
        notif_entry = _dispatch_notification(created, "Placed", config, notifier)
        if notif_entry is not None:
            repos.orders.update_order_status(
                created["order_id"],
                created["status"],
                created["status_history"],
                notification_log=[notif_entry],
                updated_at=created["updated_at"],
            )

    refreshed = repos.orders.get_order_by_id(created["order_id"]) or created
    refreshed["payment_id"] = payment["payment_id"]
    return refreshed


def get_customer_orders(order_repo: OrderRepository, user_id: str) -> list[dict[str, Any]]:
    """Return all orders placed by the given customer, newest first."""
    return order_repo.list_orders_by_user(user_id)


def employee_can_access_order(employee: dict[str, Any], order: dict[str, Any]) -> bool:
    """Verify whether an employee is authorized to view/work on a given order."""
    if employee.get("role") != "employee" or not employee.get("is_active", True):
        return False
    assigned_rest = str(employee.get("assigned_restaurant_id", "")).strip()
    if assigned_rest and assigned_rest != order.get("restaurant_id"):
        return False
    assigned_emp = str(order.get("assigned_employee_id", "")).strip()
    if assigned_emp and assigned_emp != employee["user_id"]:
        # Allow kitchen/dispatcher for same restaurant unless restricted to another courier
        emp_role = employee.get("employee_role", "")
        if emp_role == "Delivery Courier":
            return False
    return True


def get_authorized_orders_for_employee(
    repos: RepositoryContainer, employee: dict[str, Any], *, status: str | None = None
) -> list[dict[str, Any]]:
    """Return only orders that fall within this employee's restaurant/role scope."""
    all_orders = repos.orders.list_all_orders(status=status or None)
    return [
        o
        for o in all_orders
        if employee_can_access_order(employee, o) and o.get("status") != "Pending Payment"
    ]


def get_allowed_next_statuses_for_employee(
    employee: dict[str, Any], current_status: str
) -> list[str]:
    """Return allowed next workflow statuses for the employee's assigned role."""
    emp_role = str(employee.get("employee_role", "")).strip()
    transitions = _EMPLOYEE_TRANSITIONS.get(emp_role, {})
    return sorted(transitions.get(current_status, set()))


def get_order_for_viewer(
    order_repo: OrderRepository,
    order_id: str,
    viewer_user_id: str,
    *,
    viewer_role: str = "customer",
    viewer_user: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Fetch an order while strictly enforcing role-based ownership/assignment."""
    order = order_repo.get_order_by_id(order_id)
    if order is None:
        return None
    if viewer_role == "admin":
        return order
    if viewer_role == "employee":
        if viewer_user is None or not employee_can_access_order(viewer_user, order):
            raise OrderAccessError("You are not authorized to access this order.")
        return order
    if order["user_id"] != viewer_user_id:
        raise OrderAccessError("You do not have permission to view this order.")
    return order


def cancel_customer_order(
    order_repo: OrderRepository,
    order_id: str,
    user_id: str,
    *,
    customer_name: str = "Customer",
    payment_repo: Any | None = None,
) -> dict[str, Any]:
    """Allow a customer to cancel their own unpaid order and cancel any open payment attempts."""
    order = get_order_for_viewer(order_repo, order_id, user_id, viewer_role="customer")
    if order is None:
        raise OrderError("Order not found.")
    if order["status"] not in {"Placed", "Pending", "Pending Payment", "Payment Failed"}:
        raise OrderError(
            f"Orders in '{order['status']}' status can no longer be cancelled online."
        )
    if order.get("payment_status") == "Paid":
        raise OrderError("Paid orders require an administrator refund cancellation.")

    now = utc_now_iso()
    history = list(order.get("status_history", []))
    history.append(
        {
            "status": "Cancelled",
            "timestamp": now,
            "note": "Cancelled by customer before restaurant confirmation.",
            "actor_id": user_id,
            "actor_name": customer_name,
            "actor_role": "customer",
        }
    )
    updated = order_repo.update_order_status(
        order_id,
        "Cancelled",
        history,
        notification_log=order.get("notification_log", []),
        updated_at=now,
    )
    if updated is None:
        raise OrderError("Failed to update order status.")

    if order.get("payment_status") in {"Initiated", "Failed", "Pending"}:
        updated = (
            order_repo.update_order_fields(order_id, {"payment_status": "Cancelled"})
            or updated
        )

    if payment_repo is not None:
        for p in payment_repo.list_payments_by_user(user_id):
            if p.get("order_id") == order_id and p.get("status") in {"Initiated", "Failed", "Pending"}:
                payment_repo.update_payment(
                    p["payment_id"],
                    {"status": "Cancelled", "failure_reason": "Order cancelled by customer."},
                )
    return updated


def update_order_status_staff(
    repos: RepositoryContainer,
    config: Mapping[str, Any],
    order_id: str,
    new_status: str,
    *,
    actor: dict[str, Any],
    note: str = "",
    notifier: NotificationHook | None = None,
    ip_address: str = "",
) -> dict[str, Any]:
    """Transition order status with backend role enforcement, actor attribution, and SNS dispatch."""
    clean_status = (new_status or "").strip()
    if clean_status not in ALL_SUPPORTED_ORDER_STATUSES:
        raise OrderError(f"Unsupported order status '{clean_status}'.")

    order = repos.orders.get_order_by_id(order_id)
    if order is None:
        raise OrderError("Order not found.")

    actor_role = actor.get("role", "")
    if actor_role not in {"admin", "employee"}:
        raise OrderAccessError("Only authorized staff or administrators can update order status.")

    current_status = order["status"]
    if current_status == clean_status:
        raise OrderError(f"Order is already marked as {clean_status}.")
    if current_status in _TERMINAL_ORDER_STATUSES:
        raise OrderError(f"Cannot modify an order that is already {current_status}.")

    if actor_role == "employee":
        if not employee_can_access_order(actor, order):
            raise OrderAccessError("You are not authorized to manage this restaurant's order.")
        allowed = get_allowed_next_statuses_for_employee(actor, current_status)
        if clean_status not in allowed:
            raise OrderAccessError(
                f"Role '{actor.get('employee_role', 'Employee')}' cannot transition order from '{current_status}' to '{clean_status}'."
            )

    now = utc_now_iso()
    default_notes = {
        "Confirmed": "Order accepted and confirmed by the restaurant.",
        "Preparing": "Kitchen started preparing your dishes.",
        "Ready for Pickup": "Order is packed and waiting for courier pickup.",
        "Partner Assigned": "Demo delivery partner assigned and heading to restaurant.",
        "Picked Up": "Delivery partner picked up your order and started heading your way.",
        "Out for Delivery": "Delivery partner is out for delivery on your route.",
        "Delivered": "Order delivered to customer.",
        "Cancelled": f"Order cancelled by {actor.get('full_name', actor_role)}.",
    }
    history = list(order.get("status_history", []))
    history.append(
        {
            "status": clean_status,
            "timestamp": now,
            "note": note.strip() or default_notes.get(clean_status, f"Status updated to {clean_status}."),
            "actor_id": actor.get("user_id", ""),
            "actor_name": actor.get("full_name", "Staff"),
            "actor_role": actor_role,
        }
    )

    notif_log = list(order.get("notification_log", []))
    temp_order = dict(order)
    temp_order["status"] = clean_status
    notif_entry = _dispatch_notification(temp_order, clean_status, config, notifier)
    if notif_entry is not None:
        notif_log.append(notif_entry)

    updated = repos.orders.update_order_status(
        order_id,
        clean_status,
        history,
        notification_log=notif_log,
        updated_at=now,
    )
    if updated is None:
        raise OrderError("Failed to update order status.")

    updated = sync_tracking_with_status(repos, updated, clean_status)

    if clean_status == "Delivered" and updated.get("payment_method") == "Cash on Delivery":
        mark_cod_payment_collected(repos, updated, actor=actor)
        updated = repos.orders.get_order_by_id(order_id) or updated

    record_audit_event(
        repos.audit_logs,
        actor=actor,
        action="UPDATE_ORDER_STATUS",
        target_type="order",
        target_id=order_id,
        details={"from": current_status, "to": clean_status, "note": note.strip()},
        ip_address=ip_address,
    )
    return updated


def assign_order_to_employee(
    repos: RepositoryContainer,
    *,
    order_id: str,
    employee_user_id: str,
    actor: dict[str, Any],
    ip_address: str = "",
) -> dict[str, Any]:
    """Admin-only assignment of an employee to an order."""
    if actor.get("role") != "admin":
        raise OrderAccessError("Only administrators can assign orders.")
    order = repos.orders.get_order_by_id(order_id)
    if order is None:
        raise OrderError("Order not found.")

    if not employee_user_id.strip():
        updated = repos.orders.update_order_fields(
            order_id, {"assigned_employee_id": "", "assigned_employee_name": ""}
        )
    else:
        emp = repos.users.get_user_by_id(employee_user_id)
        if emp is None or emp.get("role") != "employee" or not emp.get("is_active", True):
            raise OrderError("Selected active employee not found.")
        updated = repos.orders.update_order_fields(
            order_id,
            {
                "assigned_employee_id": emp["user_id"],
                "assigned_employee_name": f"{emp['full_name']} ({emp.get('employee_id', '')})",
            },
        )

    record_audit_event(
        repos.audit_logs,
        actor=actor,
        action="ASSIGN_ORDER_EMPLOYEE",
        target_type="order",
        target_id=order_id,
        details={"employee_user_id": employee_user_id},
        ip_address=ip_address,
    )
    return updated  # type: ignore[return-value]


def update_order_status_admin(
    order_repo: OrderRepository,
    config: Mapping[str, Any],
    order_id: str,
    new_status: str,
    *,
    note: str = "",
    notifier: NotificationHook | None = None,
) -> dict[str, Any]:
    """Backward-compatible helper for transitioning an order status as admin."""
    clean_status = (new_status or "").strip()
    if clean_status not in ALL_SUPPORTED_ORDER_STATUSES:
        raise OrderError(f"Unsupported order status '{clean_status}'.")

    order = order_repo.get_order_by_id(order_id)
    if order is None:
        raise OrderError("Order not found.")

    current_status = order["status"]
    if current_status == clean_status:
        raise OrderError(f"Order is already marked as {clean_status}.")
    if current_status in _TERMINAL_ORDER_STATUSES:
        raise OrderError(f"Cannot modify an order that is already {current_status}.")

    now = utc_now_iso()
    history = list(order.get("status_history", []))
    history.append(
        {
            "status": clean_status,
            "timestamp": now,
            "note": note.strip() or f"Status updated to {clean_status}.",
            "actor_id": "admin",
            "actor_name": "Administrator",
            "actor_role": "admin",
        }
    )

    notif_log = list(order.get("notification_log", []))
    temp_order = dict(order)
    temp_order["status"] = clean_status
    notif_entry = _dispatch_notification(temp_order, clean_status, config, notifier)
    if notif_entry is not None:
        notif_log.append(notif_entry)

    updated = order_repo.update_order_status(
        order_id,
        clean_status,
        history,
        notification_log=notif_log,
        updated_at=now,
    )
    if updated is None:
        raise OrderError("Failed to update order status.")
    return updated
