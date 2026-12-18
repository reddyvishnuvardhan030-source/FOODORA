"""Dedicated Employee Portal routes with strict backend authorization boundaries."""

from __future__ import annotations

from flask import (
    Blueprint,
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

from app.services.audit_service import extract_client_ip
from app.services.auth_service import (
    AuthenticationError,
    authenticate_user,
    change_user_password,
    establish_user_session,
    sanitize_user,
    update_employee_own_profile,
)
from app.services.order_service import (
    OrderAccessError,
    OrderError,
    get_allowed_next_statuses_for_employee,
    get_authorized_orders_for_employee,
    get_order_for_viewer,
    update_order_status_staff,
)
from app.services.tracking_service import get_tracking_payload
from app.utils.decorators import employee_required
from app.utils.rate_limiter import rate_limit
from app.utils.uploads import save_uploaded_image
from app.utils.validators import ORDER_STATUSES, SNS_NOTIFICATION_STATUSES, is_safe_redirect_url

employee_bp = Blueprint("employee", __name__, url_prefix="/employee")


def _active_notifier():
    return current_app.extensions.get("order_notifier")


@employee_bp.route("/login", methods=["GET", "POST"])
@rate_limit("employee_login")
def login():
    """Dedicated employee login portal."""
    if session.get("user_id") and session.get("user_role") == "employee":
        return redirect(url_for("employee.dashboard"))

    email_value = ""
    if request.method == "POST":
        email_value = request.form.get("email", "").strip()
        repos = current_app.extensions["repos"]
        try:
            user = authenticate_user(
                repos.users,
                email=email_value,
                password=request.form.get("password"),
                required_role="employee",
            )
            establish_user_session(session, user, remember=True)
            flash(f"Signed in as {user['full_name']} ({user['employee_id']}).", "success")
            next_url = request.args.get("next") or request.form.get("next")
            if is_safe_redirect_url(next_url) and str(next_url).startswith("/employee"):
                return redirect(next_url)  # type: ignore[arg-type]
            return redirect(url_for("employee.dashboard"))
        except AuthenticationError as exc:
            flash(str(exc), "danger")

    return render_template("employee/login.html", email_value=email_value)


@employee_bp.get("")
@employee_bp.get("/")
@employee_required
def dashboard():
    """Employee operational dashboard showing role, responsibilities, and active orders."""
    repos = current_app.extensions["repos"]
    employee = sanitize_user(g.current_db_user)
    orders = get_authorized_orders_for_employee(repos, employee)  # type: ignore[arg-type]

    assigned_rest = None
    if employee and employee.get("assigned_restaurant_id"):
        assigned_rest = repos.restaurants.get_restaurant_by_id(employee["assigned_restaurant_id"])

    active_count = sum(
        1
        for o in orders
        if o["status"] in {"Placed", "Pending", "Confirmed", "Preparing", "Ready for Pickup", "Out for Delivery"}
    )
    completed_count = sum(1 for o in orders if o["status"] == "Delivered")

    return render_template(
        "employee/dashboard.html",
        employee=employee,
        assigned_restaurant=assigned_rest,
        orders=orders[:12],
        total_authorized=len(orders),
        active_count=active_count,
        completed_count=completed_count,
    )


@employee_bp.get("/orders")
@employee_required
def orders():
    """List authorized active and historical orders for this employee."""
    repos = current_app.extensions["repos"]
    employee = sanitize_user(g.current_db_user)
    status_filter = request.args.get("status", "").strip()
    if status_filter and status_filter not in ORDER_STATUSES:
        status_filter = ""

    order_list = get_authorized_orders_for_employee(
        repos, employee, status=status_filter or None  # type: ignore[arg-type]
    )
    return render_template(
        "employee/orders.html",
        employee=employee,
        orders=order_list,
        statuses=ORDER_STATUSES,
        active_status=status_filter,
    )


@employee_bp.get("/orders/<order_id>")
@employee_required
def order_detail(order_id: str):
    """Inspect an authorized order and display allowed role status actions."""
    repos = current_app.extensions["repos"]
    employee = g.current_db_user
    try:
        order = get_order_for_viewer(
            repos.orders,
            order_id,
            employee["user_id"],
            viewer_role="employee",
            viewer_user=employee,
        )
    except OrderAccessError:
        abort(403)

    if order is None:
        abort(404)

    allowed_statuses = get_allowed_next_statuses_for_employee(employee, order["status"])
    tracking = get_tracking_payload(repos, order)
    return render_template(
        "employee/order_detail.html",
        employee=sanitize_user(employee),
        order=order,
        allowed_statuses=allowed_statuses,
        tracking=tracking,
    )


@employee_bp.post("/orders/<order_id>/status")
@employee_required
def update_order_status(order_id: str):
    """Update order status strictly within the employee's authorized transitions."""
    repos = current_app.extensions["repos"]
    employee = g.current_db_user
    new_status = request.form.get("status", "").strip()
    note = request.form.get("note", "").strip()

    try:
        updated = update_order_status_staff(
            repos,
            current_app.config,
            order_id,
            new_status,
            actor=employee,
            note=note,
            notifier=_active_notifier(),
            ip_address=extract_client_ip(request),
        )
        flash(f"Order #{order_id[:8].upper()} updated to {updated['status']}.", "success")
        if updated["status"] in SNS_NOTIFICATION_STATUSES and updated.get("notification_log"):
            latest_notif = updated["notification_log"][-1]
            if latest_notif.get("status") in {"failed", "misconfigured"}:
                flash(
                    f"Notification warning: {latest_notif.get('detail', 'SNS failed.')}",
                    "warning",
                )
    except OrderAccessError as exc:
        if request.is_json or request.path.startswith("/api/"):
            return jsonify({"error": str(exc)}), 403
        abort(403)
    except OrderError as exc:
        flash(str(exc), "danger")

    return redirect(url_for("employee.order_detail", order_id=order_id))


@employee_bp.get("/menu")
@employee_required
def view_menu():
    """Read-only menu catalog view for employees (modification routes prohibited)."""
    repos = current_app.extensions["repos"]
    employee = sanitize_user(g.current_db_user)
    rest_id = (employee or {}).get("assigned_restaurant_id") or None
    restaurants = repos.restaurants.list_restaurants()
    restaurant_lookup = {r["restaurant_id"]: r["name"] for r in restaurants}
    items = repos.food_items.list_food_items(restaurant_id=rest_id)
    return render_template(
        "employee/menu_readonly.html",
        employee=employee,
        items=items,
        restaurant_lookup=restaurant_lookup,
    )


@employee_bp.route("/profile", methods=["GET", "POST"])
@employee_required
def profile():
    """Employee self-service profile edit (contact, photo, password; role/ID locked)."""
    repos = current_app.extensions["repos"]
    employee = sanitize_user(g.current_db_user)

    if request.method == "POST":
        action = request.form.get("action", "profile")
        if action == "password":
            try:
                change_user_password(
                    repos.users,
                    session["user_id"],
                    current_password=request.form.get("current_password"),
                    new_password=request.form.get("new_password"),
                    confirm_password=request.form.get("confirm_password"),
                )
                flash("Your password has been updated securely.", "success")
                return redirect(url_for("employee.profile"))
            except (AuthenticationError, ValueError) as exc:
                flash(str(exc), "danger")
        else:
            try:
                photo_url = request.form.get("profile_photo_url", "").strip()
                uploaded = save_uploaded_image(
                    request.files.get("profile_photo_file"),
                    "profiles",
                    current_app.config["UPLOAD_FOLDER"],
                )
                if uploaded:
                    photo_url = uploaded
                updated = update_employee_own_profile(
                    repos.users,
                    session["user_id"],
                    full_name=request.form.get("full_name"),
                    phone=request.form.get("phone"),
                    profile_photo_url=photo_url,
                )
                session["user_name"] = updated["full_name"]
                flash("Employee profile updated.", "success")
                return redirect(url_for("employee.profile"))
            except ValueError as exc:
                flash(str(exc), "danger")

    return render_template("employee/profile.html", employee=employee)
