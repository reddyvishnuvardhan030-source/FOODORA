"""Server-verified payment initiation, Razorpay SDK gateway, HMAC sandbox gateway, and refunds."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import uuid
from decimal import Decimal
from typing import Any, Callable, Mapping

_logger = logging.getLogger(__name__)

import razorpay
from razorpay.errors import BadRequestError, GatewayError, ServerError, SignatureVerificationError

from app.repositories.base import RepositoryContainer, utc_now_iso
from app.services.audit_service import record_audit_event
from app.utils.validators import SNS_NOTIFICATION_STATUSES


class PaymentError(ValueError):
    """Raised when payment initiation, verification, amount matching, or refund fails."""


RAZORPAY_PAYMENT_METHODS: frozenset[str] = frozenset(
    {
        "Razorpay Online Payment",
        "UPI (Razorpay)",
        "Debit / Credit Card (Razorpay)",
        "Net Banking (Razorpay)",
    }
)


def is_razorpay_method(method_name: str | None) -> bool:
    """Return True if the selected payment method routes through Razorpay."""
    return (method_name or "").strip() in RAZORPAY_PAYMENT_METHODS


def get_razorpay_mode(config: Mapping[str, Any]) -> str:
    """Return normalized Razorpay operating mode ('test' or 'live')."""
    raw = str(config.get("RAZORPAY_MODE", "test") or "test").strip().lower()
    return "live" if raw == "live" else "test"


def is_razorpay_configured(config: Mapping[str, Any]) -> bool:
    """Validate that Razorpay is enabled with credentials permitted for the configured mode."""
    if not bool(config.get("RAZORPAY_ENABLED", False)):
        return False
    key_id = str(config.get("RAZORPAY_KEY_ID", "") or "").strip()
    key_secret = str(config.get("RAZORPAY_KEY_SECRET", "") or "").strip()
    if not key_id or not key_secret:
        return False
    mode = get_razorpay_mode(config)
    if mode == "live":
        if not bool(config.get("RAZORPAY_ALLOW_LIVE", False)):
            return False
        if key_id.startswith("rzp_test_"):
            return False
    else:
        if key_id.startswith("rzp_live_"):
            return False
    return True


_CURRENCY_SYMBOLS: dict[str, str] = {
    "INR": "₹",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
}


def currency_symbol_for(currency: str | None) -> str:
    """Return printable currency symbol for templates."""
    clean = (currency or "USD").strip().upper() or "USD"
    return _CURRENCY_SYMBOLS.get(clean, f"{clean} ")


def is_sandbox_payment_enabled(config: Mapping[str, Any]) -> bool:
    """Disallow mock HMAC sandbox payments when running in production mode."""
    env_name = str(config.get("FLASK_ENV", "development") or "development").strip().lower()
    return env_name != "production"


def _supersede_unpaid_attempts(
    repos: RepositoryContainer,
    *,
    user_id: str,
    order_id: str,
    exclude_payment_id: str = "",
    reason: str = "Superseded by a newer payment attempt.",
) -> None:
    """Mark earlier unpaid Initiated/Pending payment attempts Cancelled to block replay."""
    for existing in repos.payments.list_payments_by_user(user_id):
        if existing.get("order_id") != order_id:
            continue
        if exclude_payment_id and existing.get("payment_id") == exclude_payment_id:
            continue
        if existing.get("status") in {"Initiated", "Pending"}:
            repos.payments.update_payment(
                existing["payment_id"],
                {"status": "Cancelled", "failure_reason": reason},
            )


def get_razorpay_client(
    config: Mapping[str, Any],
    client_factory: Callable[[str, str], Any] | None = None,
) -> Any:
    """Construct official Razorpay SDK client (or injected test client factory)."""
    if not is_razorpay_configured(config):
        raise PaymentError(
            "Razorpay is not enabled with valid credentials for the selected mode."
        )
    key_id = str(config["RAZORPAY_KEY_ID"]).strip()
    key_secret = str(config["RAZORPAY_KEY_SECRET"]).strip()
    if client_factory is not None:
        return client_factory(key_id, key_secret)
    return razorpay.Client(auth=(key_id, key_secret))


def _to_smallest_unit(amount: float | Decimal | str) -> int:
    dec = Decimal(str(amount)).quantize(Decimal("0.01"))
    return int((dec * Decimal("100")).quantize(Decimal("1")))


def _signing_key(config: Mapping[str, Any]) -> bytes:
    secret = str(config.get("PAYMENT_SIGNING_SECRET") or config.get("SECRET_KEY") or "").strip()
    if not secret:
        raise RuntimeError("Payment signing secret is not configured.")
    return secret.encode("utf-8")


def compute_gateway_signature(
    config: Mapping[str, Any],
    *,
    payment_id: str,
    order_id: str,
    amount: float,
    nonce: str,
    outcome: str,
) -> str:
    """Generate an HMAC-SHA256 gateway signature for sandbox server-side verification."""
    canonical = f"{payment_id}|{order_id}|{Decimal(str(amount)):.2f}|{nonce}|{outcome}"
    return hmac.new(_signing_key(config), canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def initiate_payment(
    repos: RepositoryContainer,
    config: Mapping[str, Any],
    *,
    order: dict[str, Any],
    customer_email: str,
    razorpay_client_factory: Callable[[str, str], Any] | None = None,
) -> dict[str, Any]:
    """Create a payment transaction record bound to the server-computed order total."""
    if order.get("payment_status") == "Paid":
        raise PaymentError("Order has already been paid.")
    if order.get("status") == "Cancelled":
        raise PaymentError("Cannot initiate payment for a cancelled order.")

    method = order["payment_method"]
    is_cod = method == "Cash on Delivery"
    is_razorpay = is_razorpay_method(method)
    if not is_cod and not is_razorpay and not is_sandbox_payment_enabled(config):
        raise PaymentError("Mock sandbox payments are disabled in production mode.")

    payment_id = str(uuid.uuid4())
    nonce = secrets.token_hex(16)
    receipt_number = f"RCP-{utc_now_iso()[:10].replace('-', '')}-{order['order_id'][:8].upper()}"

    if is_razorpay:
        client = get_razorpay_client(config, razorpay_client_factory)
        currency = str(config.get("RAZORPAY_CURRENCY", "INR") or "INR").strip().upper()
        amount_paise = _to_smallest_unit(order["total_amount"])
        try:
            rzp_order = client.order.create(
                {
                    "amount": amount_paise,
                    "currency": currency,
                    "receipt": f"savorya_{order['order_id'][:24]}",
                    "payment_capture": 1,
                    "notes": {
                        "internal_order_id": order["order_id"],
                        "internal_payment_id": payment_id,
                    },
                }
            )
        except (BadRequestError, GatewayError, ServerError, Exception) as exc:
            _logger.warning("Razorpay order creation failed (%s).", type(exc).__name__)
            raise PaymentError(
                "Failed to create Razorpay payment order. Verify gateway configuration and try again."
            ) from exc

        rzp_order_id = str((rzp_order or {}).get("id", "")).strip()
        if not rzp_order_id:
            raise PaymentError("Razorpay did not return a valid order ID.")
        returned_amt = rzp_order.get("amount")
        if returned_amt is not None and int(returned_amt) != amount_paise:
            raise PaymentError("Razorpay order amount mismatch detected.")

        gateway_provider = "razorpay"
        gateway_mode = get_razorpay_mode(config)
        gateway_order_id = rzp_order_id
        gateway_tx_ref = ""
        initial_status = "Initiated"
        stored_receipt = ""
    elif is_cod:
        gateway_provider = "cod"
        gateway_mode = "cod"
        gateway_order_id = ""
        gateway_tx_ref = f"COD-{order['order_id'][:8].upper()}"
        currency = str(order.get("currency") or "USD").strip().upper() or "USD"
        initial_status = "Pending"
        stored_receipt = receipt_number
    else:
        gateway_provider = "sandbox"
        gateway_mode = str(config.get("PAYMENT_GATEWAY_MODE", "sandbox"))
        gateway_order_id = ""
        gateway_tx_ref = ""
        currency = str(order.get("currency") or "USD").strip().upper() or "USD"
        initial_status = "Initiated"
        stored_receipt = ""

    _supersede_unpaid_attempts(
        repos,
        user_id=order["user_id"],
        order_id=order["order_id"],
        exclude_payment_id=payment_id,
    )

    payment = repos.payments.create_payment(
        {
            "payment_id": payment_id,
            "order_id": order["order_id"],
            "user_id": order["user_id"],
            "customer_name": order["customer_name"],
            "customer_email": customer_email,
            "amount": order["total_amount"],
            "currency": currency,
            "payment_method": method,
            "gateway_provider": gateway_provider,
            "gateway_mode": gateway_mode,
            "gateway_order_id": gateway_order_id,
            "gateway_tx_ref": gateway_tx_ref,
            "gateway_nonce": nonce,
            "status": initial_status,
            "refund_status": "None",
            "receipt_number": stored_receipt,
        }
    )

    if is_cod:
        repos.orders.update_order_fields(
            order["order_id"],
            {
                "payment_status": "Pending",
                "transaction_id": payment["payment_id"],
                "receipt_number": receipt_number,
            },
        )
    else:
        repos.orders.update_order_fields(
            order["order_id"],
            {
                "payment_status": "Initiated",
                "transaction_id": payment["payment_id"],
            },
        )
    return payment


def _finalize_paid_order(
    repos: RepositoryContainer,
    *,
    payment: dict[str, Any],
    order: dict[str, Any],
    tx_ref: str,
    note: str,
    notifier: Any | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    receipt_no = f"RCP-{now[:10].replace('-', '')}-{order['order_id'][:8].upper()}"
    updated_payment = repos.payments.update_payment(
        payment["payment_id"],
        {
            "status": "Paid",
            "gateway_tx_ref": tx_ref,
            "receipt_number": receipt_no,
            "failure_reason": "",
            "verified_at": now,
        },
    )
    history = list(order.get("status_history", []))
    history.append(
        {
            "status": "Placed",
            "timestamp": now,
            "note": note,
            "actor_id": order["user_id"],
            "actor_name": order["customer_name"],
            "actor_role": "customer",
        }
    )
    notif_log = list(order.get("notification_log", []))
    if notifier is not None and "Placed" in SNS_NOTIFICATION_STATUSES:
        notif_log.append(notifier(order, "Placed"))

    repos.orders.update_order_fields(
        order["order_id"],
        {
            "status": "Placed",
            "payment_status": "Paid",
            "transaction_id": payment["payment_id"],
            "receipt_number": receipt_no,
            "status_history": history,
            "notification_log": notif_log,
        },
    )
    return updated_payment  # type: ignore[return-value]


def _mark_payment_failed_state(
    repos: RepositoryContainer,
    *,
    payment: dict[str, Any],
    order: dict[str, Any],
    tx_ref: str,
    reason: str,
) -> dict[str, Any]:
    now = utc_now_iso()
    updated_payment = repos.payments.update_payment(
        payment["payment_id"],
        {
            "status": "Failed",
            "gateway_tx_ref": tx_ref,
            "failure_reason": reason,
        },
    )
    history = list(order.get("status_history", []))
    history.append(
        {
            "status": "Payment Failed",
            "timestamp": now,
            "note": reason,
            "actor_id": order["user_id"],
            "actor_name": order["customer_name"],
            "actor_role": "customer",
        }
    )
    repos.orders.update_order_fields(
        order["order_id"],
        {
            "status": "Payment Failed",
            "payment_status": "Failed",
            "status_history": history,
        },
    )
    return updated_payment  # type: ignore[return-value]


def _apply_fetched_razorpay_state(
    repos: RepositoryContainer,
    config: Mapping[str, Any],
    *,
    client: Any,
    payment: dict[str, Any],
    order: dict[str, Any],
    clean_rzp_order: str,
    clean_rzp_pay: str,
    notifier: Any | None = None,
) -> dict[str, Any]:
    """Fetch authoritative Razorpay payment state and validate order ID, amount, currency, and status."""
    expected_paise = _to_smallest_unit(order["total_amount"])
    try:
        fetched = client.payment.fetch(clean_rzp_pay)
    except (BadRequestError, GatewayError, ServerError, Exception) as exc:
        _logger.warning("Razorpay payment fetch failed (%s).", type(exc).__name__)
        raise PaymentError("Unable to confirm Razorpay payment status on server.") from exc

    fetched_order = str((fetched or {}).get("order_id", "")).strip()
    fetched_amt = (fetched or {}).get("amount")
    fetched_currency = str((fetched or {}).get("currency", "")).strip().upper()
    fetched_status = str((fetched or {}).get("status", "")).strip().lower()
    expected_currency = str(payment.get("currency", "INR") or "INR").strip().upper()

    if fetched_order != clean_rzp_order:
        raise PaymentError("Fetched Razorpay payment order_id does not match backend order.")
    if fetched_amt is None or int(fetched_amt) != expected_paise:
        raise PaymentError("Fetched Razorpay payment amount does not match backend total.")
    if fetched_currency and fetched_currency != expected_currency:
        raise PaymentError("Fetched Razorpay payment currency does not match backend currency.")

    if fetched_status == "authorized":
        try:
            fetched = client.payment.capture(clean_rzp_pay, expected_paise)
            fetched_status = str((fetched or {}).get("status", "")).strip().lower()
        except Exception as exc:
            _logger.warning("Razorpay payment capture failed (%s).", type(exc).__name__)
            raise PaymentError("Failed to capture authorized Razorpay payment.") from exc

    if fetched_status in {"created", "attempted", "pending"}:
        now = utc_now_iso()
        updated_payment = repos.payments.update_payment(
            payment["payment_id"],
            {
                "status": "Pending",
                "gateway_tx_ref": clean_rzp_pay,
                "failure_reason": f"Razorpay payment status is '{fetched_status}'; awaiting final confirmation.",
            },
        )
        history = list(order.get("status_history", []))
        history.append(
            {
                "status": "Pending Payment",
                "timestamp": now,
                "note": f"Razorpay payment {clean_rzp_pay} is pending confirmation (status: {fetched_status}).",
                "actor_id": order["user_id"],
                "actor_name": order["customer_name"],
                "actor_role": "customer",
            }
        )
        repos.orders.update_order_fields(
            order["order_id"],
            {
                "status": "Pending Payment",
                "payment_status": "Pending",
                "transaction_id": payment["payment_id"],
                "status_history": history,
            },
        )
        return updated_payment  # type: ignore[return-value]

    if fetched_status == "failed":
        reason = str((fetched or {}).get("error_description", "")).strip() or "Razorpay reported payment as failed."
        _mark_payment_failed_state(
            repos,
            payment=payment,
            order=order,
            tx_ref=clean_rzp_pay,
            reason=reason,
        )
        raise PaymentError(reason)

    if fetched_status != "captured":
        raise PaymentError(f"Razorpay payment not captured (status: {fetched_status or 'unknown'}).")

    return _finalize_paid_order(
        repos,
        payment=payment,
        order=order,
        tx_ref=clean_rzp_pay,
        note=f"Razorpay ({get_razorpay_mode(config)}) payment verified server-side (Ref: {clean_rzp_pay}).",
        notifier=notifier,
    )


def verify_razorpay_payment(
    repos: RepositoryContainer,
    config: Mapping[str, Any],
    *,
    payment_id: str,
    razorpay_order_id: str,
    razorpay_payment_id: str,
    razorpay_signature: str,
    notifier: Any | None = None,
    razorpay_client_factory: Callable[[str, str], Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Verify Razorpay payment signature, order ID, and amount server-side with replay safety."""
    payment = repos.payments.get_payment_by_id(payment_id)
    if payment is None:
        raise PaymentError("Payment transaction not found.")
    if payment.get("gateway_provider") != "razorpay":
        raise PaymentError("Transaction is not a Razorpay payment.")

    order = repos.orders.get_order_by_id(payment["order_id"])
    if order is None:
        raise PaymentError("Associated order not found.")
    if order["status"] == "Cancelled":
        raise PaymentError("This order was cancelled and cannot be paid.")

    clean_rzp_order = (razorpay_order_id or "").strip()
    clean_rzp_pay = (razorpay_payment_id or "").strip()
    clean_rzp_sig = (razorpay_signature or "").strip()
    if not clean_rzp_order or not clean_rzp_pay or not clean_rzp_sig:
        raise PaymentError("Incomplete Razorpay payment verification parameters.")

    expected_rzp_order = str(payment.get("gateway_order_id", "")).strip()
    if not expected_rzp_order or clean_rzp_order != expected_rzp_order:
        raise PaymentError("Razorpay order ID mismatch detected.")

    # Idempotent duplicate callback handling
    if payment["status"] == "Paid":
        if payment.get("gateway_tx_ref") == clean_rzp_pay:
            return payment, True
        raise PaymentError("Payment already settled under a different transaction reference.")

    if payment["status"] == "Cancelled":
        raise PaymentError("This payment attempt was cancelled or superseded. Start a new payment retry from the order page.")

    if order.get("payment_status") == "Paid":
        raise PaymentError("Order has already been paid under another transaction.")

    client = get_razorpay_client(config, razorpay_client_factory)
    try:
        client.utility.verify_payment_signature(
            {
                "razorpay_order_id": clean_rzp_order,
                "razorpay_payment_id": clean_rzp_pay,
                "razorpay_signature": clean_rzp_sig,
            }
        )
    except SignatureVerificationError as exc:
        raise PaymentError("Invalid Razorpay signature. Payment verification failed.") from exc
    except Exception as exc:
        _logger.warning("Razorpay signature verification error (%s).", type(exc).__name__)
        raise PaymentError("Razorpay signature verification failed.") from exc

    updated = _apply_fetched_razorpay_state(
        repos,
        config,
        client=client,
        payment=payment,
        order=order,
        clean_rzp_order=expected_rzp_order,
        clean_rzp_pay=clean_rzp_pay,
        notifier=notifier,
    )
    return updated, False


def reconcile_razorpay_pending_payment(
    repos: RepositoryContainer,
    config: Mapping[str, Any],
    *,
    payment_id: str,
    notifier: Any | None = None,
    razorpay_client_factory: Callable[[str, str], Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Re-query Razorpay for a Pending async payment to confirm capture or failure."""
    payment = repos.payments.get_payment_by_id(payment_id)
    if payment is None:
        raise PaymentError("Payment transaction not found.")
    if payment.get("gateway_provider") != "razorpay":
        raise PaymentError("Transaction is not a Razorpay payment.")

    order = repos.orders.get_order_by_id(payment["order_id"])
    if order is None:
        raise PaymentError("Associated order not found.")
    if order["status"] == "Cancelled":
        raise PaymentError("This order was cancelled and cannot be finalized.")
    if payment["status"] == "Paid":
        return payment, True
    if order.get("payment_status") == "Paid":
        raise PaymentError("Order has already been paid under another transaction.")

    rzp_order_id = str(payment.get("gateway_order_id", "")).strip()
    rzp_payment_id = str(payment.get("gateway_tx_ref", "")).strip()
    if not rzp_order_id or not rzp_payment_id or rzp_payment_id.startswith("RZP-"):
        raise PaymentError("No verified Razorpay payment reference is attached yet; please retry payment.")

    client = get_razorpay_client(config, razorpay_client_factory)
    updated = _apply_fetched_razorpay_state(
        repos,
        config,
        client=client,
        payment=payment,
        order=order,
        clean_rzp_order=rzp_order_id,
        clean_rzp_pay=rzp_payment_id,
        notifier=notifier,
    )
    return updated, False


def record_razorpay_failure(
    repos: RepositoryContainer,
    *,
    payment_id: str,
    razorpay_order_id: str = "",
    error_code: str = "",
    error_description: str = "",
    cancelled: bool = False,
) -> dict[str, Any]:
    """Record a failed or cancelled Razorpay attempt without overwriting Paid or Cancelled orders."""
    payment = repos.payments.get_payment_by_id(payment_id)
    if payment is None:
        raise PaymentError("Payment transaction not found.")
    order = repos.orders.get_order_by_id(payment["order_id"])
    if order is None:
        raise PaymentError("Associated order not found.")
    if payment["status"] == "Paid" or order.get("payment_status") == "Paid":
        return payment  # Idempotent guard: never downgrade Paid orders
    if order["status"] == "Cancelled" or payment["status"] == "Cancelled":
        return payment

    clean_code = error_code.strip().upper()
    is_cancelled = cancelled or clean_code in {"USER_CANCELLED", "CANCELLED"}
    if is_cancelled:
        reason = error_description.strip() or "Customer cancelled Razorpay checkout."
        tx_ref = razorpay_order_id.strip() or f"RZP-CANC-{uuid.uuid4().hex[:8].upper()}"
        now = utc_now_iso()
        updated_payment = repos.payments.update_payment(
            payment["payment_id"],
            {
                "status": "Cancelled",
                "gateway_tx_ref": tx_ref,
                "failure_reason": reason,
            },
        )
        history = list(order.get("status_history", []))
        history.append(
            {
                "status": "Payment Failed",
                "timestamp": now,
                "note": reason,
                "actor_id": order["user_id"],
                "actor_name": order["customer_name"],
                "actor_role": "customer",
            }
        )
        repos.orders.update_order_fields(
            order["order_id"],
            {
                "status": "Payment Failed",
                "payment_status": "Cancelled",
                "status_history": history,
            },
        )
        return updated_payment  # type: ignore[return-value]

    parts = [p for p in (error_code.strip(), error_description.strip()) if p]
    reason = " - ".join(parts) or "Razorpay payment was cancelled or declined."
    tx_ref = razorpay_order_id.strip() or f"RZP-FAIL-{uuid.uuid4().hex[:8].upper()}"
    return _mark_payment_failed_state(
        repos,
        payment=payment,
        order=order,
        tx_ref=tx_ref,
        reason=reason,
    )


def verify_and_complete_sandbox_payment(
    repos: RepositoryContainer,
    config: Mapping[str, Any],
    *,
    payment_id: str,
    reported_amount: str | float | Decimal,
    outcome: str,
    gateway_signature: str,
    gateway_tx_ref: str,
    failure_reason: str = "",
    notifier: Any | None = None,
) -> dict[str, Any]:
    """Independently verify sandbox gateway signature and amount on server before marking Paid."""
    if not is_sandbox_payment_enabled(config):
        raise PaymentError("Mock sandbox payments are disabled in production mode.")

    payment = repos.payments.get_payment_by_id(payment_id)
    if payment is None:
        raise PaymentError("Payment transaction not found.")

    order = repos.orders.get_order_by_id(payment["order_id"])
    if order is None:
        raise PaymentError("Associated order not found.")
    if order["status"] == "Cancelled":
        raise PaymentError("This order was cancelled and cannot be paid.")

    if payment["status"] == "Paid":
        return payment  # Idempotent replay protection
    if payment["status"] == "Cancelled":
        raise PaymentError("This payment attempt was cancelled or superseded. Start a new payment retry from the order page.")
    if order.get("payment_status") == "Paid":
        raise PaymentError("Order has already been paid under another transaction.")

    clean_outcome = outcome.strip().lower()
    if clean_outcome not in {"success", "failure"}:
        raise PaymentError("Unsupported payment verification outcome.")

    try:
        reported_dec = Decimal(str(reported_amount)).quantize(Decimal("0.01"))
    except Exception as exc:
        raise PaymentError("Malformed payment amount.") from exc

    expected_dec = Decimal(str(order["total_amount"])).quantize(Decimal("0.01"))
    if reported_dec != expected_dec:
        raise PaymentError("Payment amount mismatch detected during server verification.")

    expected_sig = compute_gateway_signature(
        config,
        payment_id=payment["payment_id"],
        order_id=order["order_id"],
        amount=float(expected_dec),
        nonce=payment["gateway_nonce"],
        outcome=clean_outcome,
    )
    if not hmac.compare_digest(expected_sig, (gateway_signature or "").strip()):
        raise PaymentError("Invalid payment verification signature. Transaction rejected.")

    if clean_outcome == "success":
        tx_ref = gateway_tx_ref.strip() or f"SBX-{uuid.uuid4().hex[:12].upper()}"
        return _finalize_paid_order(
            repos,
            payment=payment,
            order=order,
            tx_ref=tx_ref,
            note=f"Sandbox payment verified server-side (Ref: {tx_ref}).",
            notifier=notifier,
        )

    reason = failure_reason.strip() or "Sandbox payment declined by simulated issuer."
    tx_ref = gateway_tx_ref.strip() or f"SBX-FAIL-{uuid.uuid4().hex[:8].upper()}"
    return _mark_payment_failed_state(
        repos,
        payment=payment,
        order=order,
        tx_ref=tx_ref,
        reason=reason,
    )


def switch_order_to_cod(
    repos: RepositoryContainer,
    config: Mapping[str, Any],
    *,
    order_id: str,
    user_id: str,
    customer_email: str = "",
    notifier: Any | None = None,
) -> dict[str, Any]:
    """Convert a Pending Payment / Payment Failed order cleanly to Cash on Delivery (no duplicate order)."""
    order = repos.orders.get_order_by_id(order_id)
    if order is None:
        raise PaymentError("Order not found.")
    if order["user_id"] != user_id:
        raise PermissionError("Unauthorized.")
    if order.get("payment_status") == "Paid":
        raise PaymentError("Order is already paid.")
    if order["status"] not in {"Pending Payment", "Payment Failed"}:
        raise PaymentError("Only unpaid orders awaiting verification can switch to Cash on Delivery.")

    payment = initiate_payment(
        repos,
        config,
        order={**order, "payment_method": "Cash on Delivery"},
        customer_email=customer_email,
    )
    now = utc_now_iso()
    history = list(order.get("status_history", []))
    history.append(
        {
            "status": "Placed",
            "timestamp": now,
            "note": "Switched to Cash on Delivery; payment pending collection on delivery.",
            "actor_id": user_id,
            "actor_name": order["customer_name"],
            "actor_role": "customer",
        }
    )
    notif_log = list(order.get("notification_log", []))
    if notifier is not None and "Placed" in SNS_NOTIFICATION_STATUSES:
        notif_log.append(notifier(order, "Placed"))

    updated = repos.orders.update_order_fields(
        order_id,
        {
            "payment_method": "Cash on Delivery",
            "payment_status": "Pending",
            "transaction_id": payment["payment_id"],
            "receipt_number": payment.get("receipt_number", ""),
            "status": "Placed",
            "status_history": history,
            "notification_log": notif_log,
        },
    )
    return updated  # type: ignore[return-value]


def mark_cod_payment_collected(
    repos: RepositoryContainer,
    order: dict[str, Any],
    *,
    actor: dict[str, Any],
) -> dict[str, Any] | None:
    """Record cash collection when a COD order is delivered."""
    payment = repos.payments.get_payment_by_order_id(order["order_id"])
    if payment is None or payment["status"] == "Paid":
        return payment
    now = utc_now_iso()
    receipt_no = payment.get("receipt_number") or f"RCP-{now[:10].replace('-', '')}-{order['order_id'][:8].upper()}"
    updated = repos.payments.update_payment(
        payment["payment_id"],
        {
            "status": "Paid",
            "receipt_number": receipt_no,
            "verified_at": now,
        },
    )
    repos.orders.update_order_fields(
        order["order_id"],
        {"payment_status": "Paid", "receipt_number": receipt_no},
    )
    record_audit_event(
        repos.audit_logs,
        actor=actor,
        action="COD_PAYMENT_COLLECTED",
        target_type="payment",
        target_id=payment["payment_id"],
        details={"order_id": order["order_id"], "amount": payment["amount"]},
    )
    return updated


def process_refund_admin(
    repos: RepositoryContainer,
    *,
    order_id: str,
    action: str,
    reason: str,
    actor: dict[str, Any],
    ip_address: str = "",
    config: Mapping[str, Any] | None = None,
    razorpay_client_factory: Callable[[str, str], Any] | None = None,
) -> dict[str, Any]:
    """Initiate ('pending') or finalize ('complete') a refund (invoking Razorpay SDK if applicable)."""
    if actor.get("role") != "admin":
        raise PermissionError("Only administrators can manage refunds.")

    order = repos.orders.get_order_by_id(order_id)
    if order is None:
        raise PaymentError("Order not found.")
    payment = repos.payments.get_payment_by_order_id(order_id)
    if payment is None:
        raise PaymentError("Payment record not found for this order.")
    if payment["status"] not in {"Paid", "Refund Pending"}:
        raise PaymentError("Only Paid or Refund Pending transactions can be refunded.")

    clean_action = action.strip().lower()
    clean_reason = reason.strip() or "Customer refund processed by administrator."
    now = utc_now_iso()
    history = list(order.get("status_history", []))
    refund_ref = payment.get("refund_reference", "")

    if clean_action == "pending":
        updated_payment = repos.payments.update_payment(
            payment["payment_id"],
            {
                "status": "Refund Pending",
                "refund_status": "Pending",
                "refund_reason": clean_reason,
                "refund_amount": payment["amount"],
            },
        )
        history.append(
            {
                "status": "Refund Pending",
                "timestamp": now,
                "note": f"Refund initiated: {clean_reason}",
                "actor_id": actor["user_id"],
                "actor_name": actor["full_name"],
                "actor_role": actor["role"],
            }
        )
        repos.orders.update_order_fields(
            order_id,
            {
                "status": "Refund Pending",
                "payment_status": "Refund Pending",
                "status_history": history,
            },
        )
    elif clean_action == "complete":
        if payment.get("gateway_provider") == "razorpay" and payment.get("gateway_tx_ref"):
            if config is None or not is_razorpay_configured(config):
                raise PaymentError(
                    "Razorpay credentials must be configured to execute a Razorpay gateway refund."
                )
            client = get_razorpay_client(config, razorpay_client_factory)
            try:
                refund_resp = client.payment.refund(
                    payment["gateway_tx_ref"],
                    {
                        "amount": _to_smallest_unit(payment["amount"]),
                        "notes": {"order_id": order_id, "reason": clean_reason[:200]},
                    },
                )
            except (BadRequestError, GatewayError, ServerError, Exception) as exc:
                _logger.warning("Razorpay refund execution failed (%s).", type(exc).__name__)
                raise PaymentError("Razorpay refund could not be completed by the gateway.") from exc
            refund_ref = str((refund_resp or {}).get("id", "")).strip() or f"RZP-RFND-{uuid.uuid4().hex[:8].upper()}"
        elif not refund_ref:
            refund_ref = f"RFND-{uuid.uuid4().hex[:10].upper()}"

        updated_payment = repos.payments.update_payment(
            payment["payment_id"],
            {
                "status": "Refunded",
                "refund_status": "Refunded",
                "refund_reason": clean_reason,
                "refund_amount": payment["amount"],
                "refund_reference": refund_ref,
            },
        )
        history.append(
            {
                "status": "Refunded",
                "timestamp": now,
                "note": f"Refund completed (${payment['amount']:.2f}, Ref: {refund_ref}): {clean_reason}",
                "actor_id": actor["user_id"],
                "actor_name": actor["full_name"],
                "actor_role": actor["role"],
            }
        )
        repos.orders.update_order_fields(
            order_id,
            {
                "status": "Refunded",
                "payment_status": "Refunded",
                "status_history": history,
            },
        )
    else:
        raise PaymentError("Refund action must be 'pending' or 'complete'.")

    record_audit_event(
        repos.audit_logs,
        actor=actor,
        action=f"REFUND_{clean_action.upper()}",
        target_type="payment",
        target_id=payment["payment_id"],
        details={
            "order_id": order_id,
            "amount": payment["amount"],
            "reason": clean_reason,
            "refund_reference": refund_ref,
        },
        ip_address=ip_address,
    )
    return updated_payment  # type: ignore[return-value]
