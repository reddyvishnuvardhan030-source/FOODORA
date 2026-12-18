"""Customer checkout, verified payments, receipts, history, cancellation, and live tracking."""

from __future__ import annotations

import secrets
import uuid

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from app.services.cart_service import build_cart_summary
from app.services.order_service import (
    FULFILLMENT_STEPS,
    PAYMENT_METHODS,
    OrderAccessError,
    OrderError,
    cancel_customer_order,
    get_available_payment_methods,
    get_customer_orders,
    get_order_for_viewer,
    place_order,
)
from app.services.payment_service import (
    PaymentError,
    compute_gateway_signature,
    currency_symbol_for,
    get_razorpay_mode,
    initiate_payment,
    is_razorpay_configured,
    is_razorpay_method,
    reconcile_razorpay_pending_payment,
    record_razorpay_failure,
    switch_order_to_cod,
    verify_and_complete_sandbox_payment,
    verify_razorpay_payment,
)
from app.services.pdf_receipt import generate_order_receipt_pdf
from app.services.tracking_service import (
    advance_simulated_delivery_location,
    get_tracking_payload,
    update_delivery_location_manual,
)
from app.utils.decorators import customer_required, login_required, roles_required
from app.utils.rate_limiter import rate_limit

orders_bp = Blueprint("orders", __name__)


def _active_notifier():
    return current_app.extensions.get("order_notifier")


@orders_bp.route("/checkout", methods=["GET", "POST"])
@customer_required
def checkout():
    """Review cart, pick saved/new address, apply coupon, and place order."""
    repos = current_app.extensions["repos"]
    cart = build_cart_summary(
        session,
        repos.restaurants,
        repos.food_items,
        current_app.config,
        settings_repo=repos.settings,
        coupon_repo=repos.coupons,
    )

    if not cart["items"] or cart["restaurant"] is None:
        flash("Your cart is empty. Add items before checking out.", "warning")
        return redirect(url_for("cart.view_cart"))

    user = g.current_db_user
    saved_addresses = list(user.get("saved_addresses") or [])
    available_methods = get_available_payment_methods(current_app.config)
    form_data = {
        "customer_name": user.get("full_name", ""),
        "customer_phone": user.get("phone", ""),
        "delivery_address": user.get("address", ""),
        "payment_method": available_methods[0],
        "notes": "",
    }

    if request.method == "POST":
        submitted_token = request.form.get("checkout_token", "").strip()
        completed_map = dict(session.get("completed_checkouts") or {})
        if submitted_token and submitted_token in completed_map:
            existing = completed_map[submitted_token]
            existing_order = repos.orders.get_order_by_id(existing.get("order_id", ""))
            if existing_order is not None and existing_order.get("user_id") == user["user_id"]:
                flash("Order already submitted — redirected safely without creating a duplicate.", "info")
                if is_razorpay_method(existing_order.get("payment_method")) and existing_order.get("payment_status") != "Paid":
                    return redirect(url_for("orders.razorpay_checkout", payment_id=existing["payment_id"]))
                if existing_order.get("payment_method") != "Cash on Delivery" and existing_order.get("payment_status") != "Paid":
                    return redirect(url_for("orders.sandbox_payment_gateway", payment_id=existing["payment_id"]))
                return redirect(url_for("orders.track_order", order_id=existing_order["order_id"]))

        form_data = {
            "customer_name": request.form.get("customer_name", "").strip(),
            "customer_phone": request.form.get("customer_phone", "").strip(),
            "delivery_address": request.form.get("delivery_address", "").strip(),
            "payment_method": request.form.get("payment_method", "").strip(),
            "notes": request.form.get("notes", "").strip(),
        }
        try:
            order = place_order(
                repos,
                session,
                current_app.config,
                user_id=user["user_id"],
                customer_name=form_data["customer_name"],
                customer_phone=form_data["customer_phone"],
                delivery_address=form_data["delivery_address"],
                payment_method=form_data["payment_method"],
                notes=form_data["notes"],
                customer_email=user.get("email", ""),
                notifier=_active_notifier(),
                razorpay_client_factory=current_app.extensions.get("razorpay_client_factory"),
            )
            if submitted_token:
                completed_map[submitted_token] = {
                    "order_id": order["order_id"],
                    "payment_id": order["payment_id"],
                }
                if len(completed_map) > 10:
                    oldest = next(iter(completed_map))
                    completed_map.pop(oldest, None)
                session["completed_checkouts"] = completed_map
            session.pop("active_checkout_token", None)

            if is_razorpay_method(order["payment_method"]):
                return redirect(url_for("orders.razorpay_checkout", payment_id=order["payment_id"]))
            if order["payment_method"] != "Cash on Delivery":
                return redirect(
                    url_for("orders.sandbox_payment_gateway", payment_id=order["payment_id"])
                )
            flash("Order placed! Track your delivery progress below.", "success")
            return redirect(url_for("orders.track_order", order_id=order["order_id"]))
        except (OrderError, ValueError) as exc:
            flash(str(exc), "danger")

    checkout_token = session.get("active_checkout_token") or secrets.token_hex(16)
    session["active_checkout_token"] = checkout_token

    return render_template(
        "orders/checkout.html",
        cart=cart,
        form_data=form_data,
        saved_addresses=saved_addresses,
        payment_methods=available_methods,
        razorpay_configured=is_razorpay_configured(current_app.config),
        razorpay_mode=get_razorpay_mode(current_app.config),
        checkout_token=checkout_token,
    )


@orders_bp.get("/payments/sandbox/<payment_id>")
@customer_required
def sandbox_payment_gateway(payment_id: str):
    """Render clearly labeled sandbox test payment verification gateway."""
    repos = current_app.extensions["repos"]
    payment = repos.payments.get_payment_by_id(payment_id)
    if payment is None:
        abort(404)
    if payment["user_id"] != session["user_id"]:
        abort(403)

    order = repos.orders.get_order_by_id(payment["order_id"])
    if order is None:
        abort(404)

    if payment["status"] == "Paid":
        return redirect(url_for("orders.track_order", order_id=order["order_id"]))

    success_sig = compute_gateway_signature(
        current_app.config,
        payment_id=payment["payment_id"],
        order_id=order["order_id"],
        amount=payment["amount"],
        nonce=payment["gateway_nonce"],
        outcome="success",
    )
    failure_sig = compute_gateway_signature(
        current_app.config,
        payment_id=payment["payment_id"],
        order_id=order["order_id"],
        amount=payment["amount"],
        nonce=payment["gateway_nonce"],
        outcome="failure",
    )
    return render_template(
        "orders/payment_gateway.html",
        payment=payment,
        order=order,
        success_sig=success_sig,
        failure_sig=failure_sig,
        suggested_tx_ref=f"SBX-{uuid.uuid4().hex[:12].upper()}",
    )


@orders_bp.post("/payments/sandbox/<payment_id>/verify")
@customer_required
@rate_limit("payment_verify")
def verify_sandbox_payment(payment_id: str):
    """Server-side verification of sandbox payment signature and exact order total."""
    repos = current_app.extensions["repos"]
    payment = repos.payments.get_payment_by_id(payment_id)
    if payment is None:
        abort(404)
    if payment["user_id"] != session["user_id"]:
        abort(403)

    outcome = request.form.get("outcome", "").strip().lower()
    reported_amount = request.form.get("reported_amount", "")
    signature = request.form.get("gateway_signature", "")
    tx_ref = request.form.get("gateway_tx_ref", "")
    failure_reason = request.form.get("failure_reason", "")

    try:
        verified = verify_and_complete_sandbox_payment(
            repos,
            current_app.config,
            payment_id=payment_id,
            reported_amount=reported_amount,
            outcome=outcome,
            gateway_signature=signature,
            gateway_tx_ref=tx_ref,
            failure_reason=failure_reason,
            notifier=_active_notifier(),
        )
    except PaymentError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("orders.sandbox_payment_gateway", payment_id=payment_id)), 400

    if verified["status"] == "Paid":
        flash(
            f"Sandbox payment verified! Receipt {verified['receipt_number']} generated.",
            "success",
        )
    else:
        flash(
            f"Payment failed: {verified.get('failure_reason', 'Declined')}. You can retry below.",
            "danger",
        )
    return redirect(url_for("orders.track_order", order_id=verified["order_id"]))


@orders_bp.get("/payments/razorpay/<payment_id>")
@customer_required
def razorpay_checkout(payment_id: str):
    """Render Razorpay Checkout UI bound to a backend-created Razorpay Order ID."""
    repos = current_app.extensions["repos"]
    payment = repos.payments.get_payment_by_id(payment_id)
    if payment is None:
        abort(404)
    if payment["user_id"] != session["user_id"]:
        abort(403)
    if payment.get("gateway_provider") != "razorpay":
        return redirect(url_for("orders.sandbox_payment_gateway", payment_id=payment_id))

    order = repos.orders.get_order_by_id(payment["order_id"])
    if order is None:
        abort(404)
    if payment["status"] == "Paid":
        return redirect(url_for("orders.track_order", order_id=order["order_id"]))
    if order["status"] == "Cancelled" or order.get("payment_status") == "Cancelled":
        flash("This order was cancelled and can no longer accept payment.", "danger")
        return redirect(url_for("orders.track_order", order_id=order["order_id"]))
    if payment["status"] == "Cancelled":
        flash("This payment attempt was cancelled or superseded. Start a new payment retry below.", "warning")
        return redirect(url_for("orders.track_order", order_id=order["order_id"]))

    amount_paise = int(round(float(payment["amount"]) * 100))
    method_label = payment.get("payment_method", "")
    preferred_method = ""
    if "UPI" in method_label:
        preferred_method = "upi"
    elif "Card" in method_label:
        preferred_method = "card"
    elif "Net Banking" in method_label:
        preferred_method = "netbanking"

    return render_template(
        "orders/razorpay_checkout.html",
        payment=payment,
        order=order,
        razorpay_key_id=current_app.config.get("RAZORPAY_KEY_ID", ""),
        amount_paise=amount_paise,
        currency_symbol=currency_symbol_for(payment.get("currency")),
        gateway_mode=payment.get("gateway_mode", "test"),
        preferred_method=preferred_method,
    )


@orders_bp.post("/payments/razorpay/<payment_id>/verify")
@customer_required
@rate_limit("payment_verify")
def verify_razorpay_payment_route(payment_id: str):
    """Verify Razorpay signature, order ID, and amount strictly on the backend."""
    repos = current_app.extensions["repos"]
    payment = repos.payments.get_payment_by_id(payment_id)
    if payment is None:
        abort(404)
    if payment["user_id"] != session["user_id"]:
        abort(403)

    payload = request.get_json(silent=True) or dict(request.form)
    is_json = request.is_json or "application/json" in request.headers.get("Accept", "")
    try:
        verified, is_duplicate = verify_razorpay_payment(
            repos,
            current_app.config,
            payment_id=payment_id,
            razorpay_order_id=str(payload.get("razorpay_order_id", "")),
            razorpay_payment_id=str(payload.get("razorpay_payment_id", "")),
            razorpay_signature=str(payload.get("razorpay_signature", "")),
            notifier=_active_notifier(),
            razorpay_client_factory=current_app.extensions.get("razorpay_client_factory"),
        )
    except PaymentError as exc:
        if is_json:
            return jsonify({"error": str(exc)}), 400
        flash(str(exc), "danger")
        return redirect(url_for("orders.razorpay_checkout", payment_id=payment_id)), 400

    track_url = url_for("orders.track_order", order_id=verified["order_id"])
    if verified["status"] == "Pending":
        pending_msg = "Payment is awaiting final confirmation from Razorpay."
        if is_json:
            return (
                jsonify(
                    {
                        "status": "Pending",
                        "duplicate": False,
                        "message": pending_msg,
                        "redirect_url": track_url,
                    }
                ),
                200,
            )
        flash(pending_msg, "warning")
        return redirect(track_url)

    if is_json:
        return (
            jsonify(
                {
                    "status": verified["status"],
                    "duplicate": is_duplicate,
                    "receipt_number": verified.get("receipt_number", ""),
                    "redirect_url": track_url,
                }
            ),
            200,
        )
    flash(
        f"Razorpay payment verified! Receipt {verified['receipt_number']} ready.",
        "success",
    )
    return redirect(track_url)


@orders_bp.post("/payments/razorpay/<payment_id>/status-check")
@customer_required
@rate_limit("payment_verify")
def check_razorpay_pending_status_route(payment_id: str):
    """Re-check an asynchronous Pending Razorpay payment against the Razorpay API."""
    repos = current_app.extensions["repos"]
    payment = repos.payments.get_payment_by_id(payment_id)
    if payment is None:
        abort(404)
    if payment["user_id"] != session["user_id"]:
        abort(403)

    is_json = request.is_json or "application/json" in request.headers.get("Accept", "")
    try:
        updated, is_duplicate = reconcile_razorpay_pending_payment(
            repos,
            current_app.config,
            payment_id=payment_id,
            notifier=_active_notifier(),
            razorpay_client_factory=current_app.extensions.get("razorpay_client_factory"),
        )
    except PaymentError as exc:
        if is_json:
            return jsonify({"error": str(exc)}), 400
        flash(str(exc), "danger")
        return redirect(url_for("orders.track_order", order_id=payment["order_id"]))

    track_url = url_for("orders.track_order", order_id=updated["order_id"])
    if is_json:
        return jsonify(
            {
                "status": updated["status"],
                "duplicate": is_duplicate,
                "receipt_number": updated.get("receipt_number", ""),
                "redirect_url": track_url,
            }
        ), 200
    if updated["status"] == "Paid":
        flash(f"Razorpay payment confirmed! Receipt {updated.get('receipt_number', '')} ready.", "success")
    else:
        flash("Payment is still awaiting confirmation from Razorpay.", "info")
    return redirect(track_url)


@orders_bp.post("/payments/razorpay/<payment_id>/failed")
@customer_required
def fail_razorpay_payment_route(payment_id: str):
    """Record a failed or cancelled Razorpay payment attempt cleanly."""
    repos = current_app.extensions["repos"]
    payment = repos.payments.get_payment_by_id(payment_id)
    if payment is None:
        abort(404)
    if payment["user_id"] != session["user_id"]:
        abort(403)

    payload = request.get_json(silent=True) or dict(request.form)
    is_json = request.is_json or "application/json" in request.headers.get("Accept", "")
    cancelled_flag = str(payload.get("cancelled", "")).strip().lower() in {"1", "true", "yes"}
    updated = record_razorpay_failure(
        repos,
        payment_id=payment_id,
        razorpay_order_id=str(payload.get("razorpay_order_id", "")),
        error_code=str(payload.get("error_code", "")),
        error_description=str(payload.get("error_description", "")),
        cancelled=cancelled_flag,
    )
    track_url = url_for("orders.track_order", order_id=updated["order_id"])
    if is_json:
        return jsonify({"status": updated["status"], "redirect_url": track_url}), 200
    if updated["status"] == "Cancelled":
        flash("Razorpay payment was cancelled. You can retry payment or switch to Cash on Delivery.", "warning")
    else:
        flash(f"Razorpay payment failed: {updated.get('failure_reason', 'Declined')}", "danger")
    return redirect(track_url)


@orders_bp.post("/orders/<order_id>/retry-payment")
@customer_required
def retry_order_payment(order_id: str):
    """Initiate a fresh payment attempt for a failed/pending online order."""
    repos = current_app.extensions["repos"]
    try:
        order = get_order_for_viewer(
            repos.orders, order_id, session["user_id"], viewer_role="customer"
        )
    except OrderAccessError:
        abort(403)

    if order is None:
        abort(404)
    if order["status"] not in {"Payment Failed", "Pending Payment"}:
        flash("This order is not awaiting payment.", "warning")
        return redirect(url_for("orders.track_order", order_id=order_id))

    user = g.current_db_user
    try:
        new_payment = initiate_payment(
            repos,
            current_app.config,
            order=order,
            customer_email=user.get("email", ""),
            razorpay_client_factory=current_app.extensions.get("razorpay_client_factory"),
        )
    except PaymentError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("orders.track_order", order_id=order_id))

    if new_payment.get("gateway_provider") == "razorpay":
        return redirect(url_for("orders.razorpay_checkout", payment_id=new_payment["payment_id"]))
    return redirect(url_for("orders.sandbox_payment_gateway", payment_id=new_payment["payment_id"]))


@orders_bp.post("/orders/<order_id>/switch-cod")
@customer_required
def switch_to_cod_route(order_id: str):
    """Switch an unpaid/failed online order cleanly to Cash on Delivery without duplicating."""
    repos = current_app.extensions["repos"]
    user = g.current_db_user
    try:
        switch_order_to_cod(
            repos,
            current_app.config,
            order_id=order_id,
            user_id=user["user_id"],
            customer_email=user.get("email", ""),
            notifier=_active_notifier(),
        )
        flash("Order confirmed with Cash on Delivery (payment pending collection on delivery).", "success")
    except PermissionError:
        abort(403)
    except PaymentError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("orders.track_order", order_id=order_id))


@orders_bp.get("/orders")
@customer_required
def order_history():
    """Display the logged-in customer's past and active orders."""
    repos = current_app.extensions["repos"]
    orders = get_customer_orders(repos.orders, session["user_id"])
    return render_template("orders/history.html", orders=orders)


@orders_bp.get("/orders/live")
@customer_required
def live_tracking():
    """Open the customer's active order live delivery map, or fallback to latest order / history."""
    repos = current_app.extensions["repos"]
    orders = get_customer_orders(repos.orders, session["user_id"])
    if not orders:
        flash("You have no orders yet. Browse restaurants to place an order and track it live.", "info")
        return redirect(url_for("orders.order_history"))

    active_statuses = {
        "Placed",
        "Pending",
        "Confirmed",
        "Preparing",
        "Ready for Pickup",
        "Partner Assigned",
        "Picked Up",
        "Out for Delivery",
    }
    target = next((o for o in orders if o.get("status") in active_statuses), orders[0])
    return redirect(url_for("orders.track_order", order_id=target["order_id"]))


@orders_bp.get("/orders/<order_id>")
@login_required
def track_order(order_id: str):
    """Display live status tracking, timeline, payment summary, and receipt links."""
    repos = current_app.extensions["repos"]
    viewer_role = session.get("user_role", "customer")
    try:
        order = get_order_for_viewer(
            repos.orders,
            order_id,
            session["user_id"],
            viewer_role=viewer_role,
            viewer_user=g.current_db_user,
        )
    except OrderAccessError:
        abort(403)

    if order is None:
        abort(404)

    payment = repos.payments.get_payment_by_order_id(order_id)
    restaurant = repos.restaurants.get_restaurant_by_id(order["restaurant_id"])
    tracking = get_tracking_payload(repos, order)
    effective_status = "Placed" if order["status"] == "Pending" else order["status"]
    current_step_index = (
        FULFILLMENT_STEPS.index(effective_status)
        if effective_status in FULFILLMENT_STEPS
        else -1
    )
    return render_template(
        "orders/track.html",
        order=order,
        payment=payment,
        restaurant=restaurant,
        tracking=tracking,
        steps=FULFILLMENT_STEPS,
        current_step_index=current_step_index,
        is_razorpay=is_razorpay_method(order.get("payment_method")),
        currency_symbol=currency_symbol_for((payment or {}).get("currency", "USD")),
    )


def _is_receipt_available(order: dict[str, Any], payment: dict[str, Any] | None) -> bool:
    """Allow receipts for verified/refunded orders and pending Cash on Delivery orders only."""
    order_pay_status = order.get("payment_status", "")
    pay_status = (payment or {}).get("status", order_pay_status)
    if order_pay_status in {"Paid", "Refund Pending", "Refunded"} or pay_status in {
        "Paid",
        "Refund Pending",
        "Refunded",
    }:
        return True
    return order.get("payment_method") == "Cash on Delivery" and order_pay_status == "Pending"


@orders_bp.get("/orders/<order_id>/receipt")
@login_required
def view_receipt(order_id: str):
    """Display an official printable HTML receipt for a verified/COD order."""
    repos = current_app.extensions["repos"]
    viewer_role = session.get("user_role", "customer")
    if viewer_role == "employee":
        abort(403)
    try:
        order = get_order_for_viewer(
            repos.orders, order_id, session["user_id"], viewer_role=viewer_role
        )
    except OrderAccessError:
        abort(403)
    if order is None:
        abort(404)

    payment = repos.payments.get_payment_by_order_id(order_id)
    if not _is_receipt_available(order, payment):
        flash("A receipt is available once payment is verified.", "warning")
        return redirect(url_for("orders.track_order", order_id=order_id))

    restaurant = repos.restaurants.get_restaurant_by_id(order["restaurant_id"])
    return render_template(
        "orders/receipt.html",
        order=order,
        payment=payment,
        restaurant=restaurant,
    )


@orders_bp.get("/orders/<order_id>/receipt.pdf")
@login_required
def download_receipt_pdf(order_id: str):
    """Generate and download a real PDF receipt for an authorized order."""
    repos = current_app.extensions["repos"]
    viewer_role = session.get("user_role", "customer")
    if viewer_role == "employee":
        abort(403)
    try:
        order = get_order_for_viewer(
            repos.orders, order_id, session["user_id"], viewer_role=viewer_role
        )
    except OrderAccessError:
        abort(403)
    if order is None:
        abort(404)

    payment = repos.payments.get_payment_by_order_id(order_id)
    if not _is_receipt_available(order, payment):
        return jsonify({"error": "Receipt unavailable until payment is verified."}), 400

    restaurant = repos.restaurants.get_restaurant_by_id(order["restaurant_id"])
    pdf_bytes = generate_order_receipt_pdf(order, payment, restaurant)
    receipt_no = (
        (payment or {}).get("receipt_number")
        or order.get("receipt_number")
        or f"RCP-{order_id[:8].upper()}"
    )
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{receipt_no}.pdf"'},
    )


def _authorized_order_for_api(order_id: str) -> tuple[dict[str, Any] | None, tuple[Any, int] | None]:
    """Load an order for API endpoints while enforcing customer/staff/admin RBAC."""
    repos = current_app.extensions["repos"]
    try:
        order = get_order_for_viewer(
            repos.orders,
            order_id,
            session["user_id"],
            viewer_role=session.get("user_role", "customer"),
            viewer_user=g.current_db_user,
        )
    except OrderAccessError:
        return None, (jsonify({"error": "You do not have permission to view this order."}), 403)

    if order is None:
        return None, (jsonify({"error": "Order not found."}), 404)
    return order, None


@orders_bp.get("/api/orders/<order_id>/status")
@login_required
def api_order_status(order_id: str):
    """Return latest order status, timeline, and ETA summary JSON for live polling."""
    order, err_resp = _authorized_order_for_api(order_id)
    if err_resp is not None or order is None:
        return err_resp
    repos = current_app.extensions["repos"]
    payload = get_tracking_payload(repos, order)
    return (
        jsonify(
            {
                "order_id": order["order_id"],
                "status": order["status"],
                "payment_status": order.get("payment_status", "Pending"),
                "status_history": order.get("status_history", []),
                "updated_at": order.get("updated_at", ""),
                "last_updated_at": payload["last_updated_at"],
                "eta_minutes": payload["route"]["eta_minutes"],
                "distance_remaining_km": payload["route"]["distance_remaining_km"],
            }
        ),
        200,
    )


@orders_bp.get("/api/orders/<order_id>/tracking")
@login_required
def api_order_tracking(order_id: str):
    """Return complete live map tracking state, partner details, route polyline, and ETA."""
    order, err_resp = _authorized_order_for_api(order_id)
    if err_resp is not None or order is None:
        return err_resp
    repos = current_app.extensions["repos"]
    return jsonify(get_tracking_payload(repos, order)), 200


@orders_bp.get("/api/orders/<order_id>/partner")
@login_required
def api_order_partner(order_id: str):
    """Return assigned demo delivery partner details for an authorized order."""
    order, err_resp = _authorized_order_for_api(order_id)
    if err_resp is not None or order is None:
        return err_resp
    repos = current_app.extensions["repos"]
    payload = get_tracking_payload(repos, order)
    return (
        jsonify(
            {
                "order_id": order["order_id"],
                "status": order["status"],
                "delivery_partner": payload["delivery_partner"],
                "eta_minutes": payload["route"]["eta_minutes"],
                "is_demo": True,
            }
        ),
        200,
    )


@orders_bp.get("/api/orders/<order_id>/route")
@login_required
def api_order_route(order_id: str):
    """Return restaurant/customer coordinates, street polyline, distance remaining, and ETA."""
    order, err_resp = _authorized_order_for_api(order_id)
    if err_resp is not None or order is None:
        return err_resp
    repos = current_app.extensions["repos"]
    payload = get_tracking_payload(repos, order)
    return (
        jsonify(
            {
                "order_id": order["order_id"],
                "status": order["status"],
                "restaurant": payload["restaurant"],
                "customer": payload["customer"],
                "route": payload["route"],
                "last_updated_at": payload["last_updated_at"],
            }
        ),
        200,
    )


@orders_bp.post("/api/orders/<order_id>/tracking/advance")
@login_required
def api_advance_demo_tracking(order_id: str):
    """Advance simulated demo partner position one step along the persisted route."""
    order, err_resp = _authorized_order_for_api(order_id)
    if err_resp is not None or order is None:
        return err_resp
    repos = current_app.extensions["repos"]
    updated = advance_simulated_delivery_location(
        repos,
        current_app.config,
        order_id,
        steps_ahead=1,
        notifier=_active_notifier(),
    )
    return jsonify(get_tracking_payload(repos, updated)), 200


@orders_bp.post("/api/orders/<order_id>/tracking/location")
@roles_required("admin", "employee")
def api_update_delivery_location(order_id: str):
    """Allow authorized admin or delivery staff to update explicit partner coordinates."""
    repos = current_app.extensions["repos"]
    if session.get("user_role") == "employee":
        order, err_resp = _authorized_order_for_api(order_id)
        if err_resp is not None or order is None:
            return err_resp

    payload = request.get_json(silent=True) or dict(request.form)
    try:
        lat = float(payload.get("lat"))
        lng = float(payload.get("lng"))
    except (TypeError, ValueError):
        return jsonify({"error": "Valid numeric 'lat' and 'lng' coordinates are required."}), 400

    try:
        updated = update_delivery_location_manual(
            repos,
            order_id,
            lat=lat,
            lng=lng,
            actor=g.current_db_user,
        )
    except ValueError as exc:
        code = 404 if "not found" in str(exc).lower() else 400
        return jsonify({"error": str(exc)}), code
    return jsonify(get_tracking_payload(repos, updated)), 200


@orders_bp.post("/orders/<order_id>/cancel")
@customer_required
def cancel_order(order_id: str):
    """Allow customer to cancel a Placed/Pending order via CSRF-protected POST."""
    repos = current_app.extensions["repos"]
    try:
        cancel_customer_order(
            repos.orders,
            order_id,
            session["user_id"],
            customer_name=session.get("user_name", "Customer"),
            payment_repo=repos.payments,
        )
        flash("Your order has been cancelled.", "info")
    except OrderAccessError:
        abort(403)
    except OrderError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("orders.track_order", order_id=order_id))
