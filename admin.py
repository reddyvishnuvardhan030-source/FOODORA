"""Admin portal routes: full RBAC-protected management, financials, employees, refunds & audit logs."""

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

from app.services.analytics_service import compute_admin_statistics
from app.services.audit_service import extract_client_ip, record_audit_event
from app.services.auth_service import (
    AuthenticationError,
    authenticate_user,
    create_employee_admin,
    establish_user_session,
    sanitize_user,
    toggle_user_active_admin,
    update_employee_admin,
)
from app.services.catalog_service import (
    create_food_item_admin,
    create_restaurant_admin,
    delete_food_item_admin,
    delete_restaurant_admin,
    update_food_item_admin,
    update_restaurant_admin,
)
from app.services.order_service import (
    OrderError,
    assign_order_to_employee,
    update_order_status_staff,
)
from app.services.payment_service import PaymentError, process_refund_admin
from app.services.settings_service import (
    add_food_category,
    create_coupon_admin,
    get_financial_settings,
    get_food_categories,
    remove_food_category,
    update_financial_settings,
)
from app.services.tracking_service import (
    DEMO_DELIVERY_PARTNERS,
    advance_simulated_delivery_location,
    assign_demo_delivery_partner,
    get_tracking_payload,
)
from app.utils.decorators import admin_required
from app.utils.rate_limiter import rate_limit
from app.utils.uploads import save_uploaded_image
from app.utils.validators import (
    EMPLOYEE_ROLES,
    ORDER_STATUSES,
    SNS_NOTIFICATION_STATUSES,
    is_safe_redirect_url,
)

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def _active_notifier():
    return current_app.extensions.get("order_notifier")


def _audit(action: str, target_type: str, target_id: str, details: dict | None = None) -> None:
    repos = current_app.extensions["repos"]
    actor = getattr(g, "current_db_user", None) or {
        "user_id": session.get("user_id", ""),
        "full_name": session.get("user_name", "Admin"),
        "role": session.get("user_role", "admin"),
    }
    record_audit_event(
        repos.audit_logs,
        actor=actor,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=details,
        ip_address=extract_client_ip(request),
    )


@admin_bp.route("/login", methods=["GET", "POST"])
@rate_limit("admin_login")
def login():
    """Dedicated admin authentication route requiring admin role."""
    if session.get("user_id") and session.get("user_role") == "admin":
        return redirect(url_for("admin.dashboard"))

    email_value = ""
    if request.method == "POST":
        email_value = request.form.get("email", "").strip()
        repos = current_app.extensions["repos"]
        try:
            user = authenticate_user(
                repos.users,
                email=email_value,
                password=request.form.get("password"),
                required_role="admin",
            )
            establish_user_session(session, user, remember=True)
            flash(f"Signed in to Admin Portal as {user['full_name']}.", "success")
            next_url = request.args.get("next") or request.form.get("next")
            if is_safe_redirect_url(next_url) and str(next_url).startswith("/admin"):
                return redirect(next_url)  # type: ignore[arg-type]
            return redirect(url_for("admin.dashboard"))
        except AuthenticationError as exc:
            flash(str(exc), "danger")

    return render_template("admin/login.html", email_value=email_value)


@admin_bp.get("")
@admin_bp.get("/")
@admin_required
def dashboard():
    """Admin overview with real database KPI metrics, charts, and popular items."""
    repos = current_app.extensions["repos"]
    stats = compute_admin_statistics(repos)
    return render_template("admin/dashboard.html", stats=stats)


@admin_bp.get("/restaurants")
@admin_required
def restaurants():
    """List and manage all restaurants."""
    repos = current_app.extensions["repos"]
    all_restaurants = repos.restaurants.list_restaurants()
    all_items = repos.food_items.list_food_items()
    counts: dict[str, int] = {}
    for item in all_items:
        counts[item["restaurant_id"]] = counts.get(item["restaurant_id"], 0) + 1
    return render_template(
        "admin/restaurants.html",
        restaurants=all_restaurants,
        item_counts=counts,
    )


@admin_bp.post("/restaurants/create")
@admin_required
def create_restaurant():
    """Create a new restaurant from the admin workspace."""
    repos = current_app.extensions["repos"]
    try:
        image_url = request.form.get("image_url", "").strip()
        uploaded_img = save_uploaded_image(
            request.files.get("image_file"),
            "restaurants",
            current_app.config["UPLOAD_FOLDER"],
        )
        if uploaded_img:
            image_url = uploaded_img

        logo_url = request.form.get("logo_url", "").strip()
        uploaded_logo = save_uploaded_image(
            request.files.get("logo_file"),
            "logos",
            current_app.config["UPLOAD_FOLDER"],
        )
        if uploaded_logo:
            logo_url = uploaded_logo

        created = create_restaurant_admin(
            repos.restaurants,
            name=request.form.get("name"),
            cuisine=request.form.get("cuisine"),
            description=request.form.get("description"),
            image_url=image_url,
            logo_url=logo_url,
            address=request.form.get("address"),
            phone=request.form.get("phone"),
            delivery_time_mins=request.form.get("delivery_time_mins"),
            rating=request.form.get("rating"),
            is_active=request.form.get("is_active") == "on",
        )
        _audit("CREATE_RESTAURANT", "restaurant", created["restaurant_id"], {"name": created["name"]})
        flash(f"Restaurant '{created['name']}' created.", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("admin.restaurants"))


@admin_bp.route("/restaurants/<restaurant_id>/edit", methods=["GET", "POST"])
@admin_required
def edit_restaurant(restaurant_id: str):
    """Edit an existing restaurant."""
    repos = current_app.extensions["repos"]
    restaurant = repos.restaurants.get_restaurant_by_id(restaurant_id)
    if restaurant is None:
        abort(404)

    if request.method == "POST":
        try:
            image_url = request.form.get("image_url", "").strip()
            uploaded_img = save_uploaded_image(
                request.files.get("image_file"),
                "restaurants",
                current_app.config["UPLOAD_FOLDER"],
            )
            if uploaded_img:
                image_url = uploaded_img

            logo_url = request.form.get("logo_url", "").strip()
            uploaded_logo = save_uploaded_image(
                request.files.get("logo_file"),
                "logos",
                current_app.config["UPLOAD_FOLDER"],
            )
            if uploaded_logo:
                logo_url = uploaded_logo

            updated = update_restaurant_admin(
                repos.restaurants,
                restaurant_id,
                name=request.form.get("name"),
                cuisine=request.form.get("cuisine"),
                description=request.form.get("description"),
                image_url=image_url,
                logo_url=logo_url,
                address=request.form.get("address"),
                phone=request.form.get("phone"),
                delivery_time_mins=request.form.get("delivery_time_mins"),
                rating=request.form.get("rating"),
                is_active=request.form.get("is_active") == "on",
            )
            _audit("UPDATE_RESTAURANT", "restaurant", restaurant_id, {"name": updated["name"]})
            flash(f"Updated '{updated['name']}'.", "success")
            return redirect(url_for("admin.restaurants"))
        except ValueError as exc:
            flash(str(exc), "danger")

    return render_template("admin/restaurant_edit.html", restaurant=restaurant)


@admin_bp.post("/restaurants/<restaurant_id>/delete")
@admin_required
def delete_restaurant(restaurant_id: str):
    """Delete a restaurant and its associated dishes."""
    repos = current_app.extensions["repos"]
    existing = repos.restaurants.get_restaurant_by_id(restaurant_id)
    if delete_restaurant_admin(repos, restaurant_id):
        _audit(
            "DELETE_RESTAURANT",
            "restaurant",
            restaurant_id,
            {"name": existing["name"] if existing else ""},
        )
        flash("Restaurant and its menu items were deleted.", "info")
    else:
        flash("Restaurant not found.", "warning")
    return redirect(url_for("admin.restaurants"))


@admin_bp.get("/menu")
@admin_required
def menu_items():
    """List and manage all food items across restaurants."""
    repos = current_app.extensions["repos"]
    selected_restaurant_id = request.args.get("restaurant_id", "").strip()
    selected_category = request.args.get("category", "").strip()

    all_restaurants = repos.restaurants.list_restaurants()
    restaurant_lookup = {r["restaurant_id"]: r["name"] for r in all_restaurants}
    categories = get_food_categories(repos.settings)

    items = repos.food_items.list_food_items(
        restaurant_id=selected_restaurant_id or None,
        category=selected_category or None,
    )
    return render_template(
        "admin/menu_items.html",
        items=items,
        restaurants=all_restaurants,
        restaurant_lookup=restaurant_lookup,
        categories=categories,
        selected_restaurant_id=selected_restaurant_id,
        selected_category=selected_category,
    )


@admin_bp.post("/menu/create")
@admin_required
def create_menu_item():
    """Add a food item to a restaurant's menu (with optional uploaded image and sale price)."""
    repos = current_app.extensions["repos"]
    try:
        image_url = request.form.get("image_url", "").strip()
        uploaded = save_uploaded_image(
            request.files.get("image_file"),
            "foods",
            current_app.config["UPLOAD_FOLDER"],
        )
        if uploaded:
            image_url = uploaded

        created = create_food_item_admin(
            repos,
            restaurant_id=request.form.get("restaurant_id"),
            name=request.form.get("name"),
            category=request.form.get("category"),
            description=request.form.get("description"),
            price=request.form.get("price"),
            discounted_price=request.form.get("discounted_price"),
            image_url=image_url,
            is_veg=request.form.get("is_veg") == "on",
            is_available=request.form.get("is_available") == "on",
            prep_time_mins=request.form.get("prep_time_mins"),
            is_featured=request.form.get("is_featured") == "on",
        )
        _audit(
            "CREATE_FOOD_ITEM",
            "food_item",
            created["item_id"],
            {"name": created["name"], "price": created["price"]},
        )
        flash(f"Dish '{created['name']}' added to menu.", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("admin.menu_items"))


@admin_bp.route("/menu/<item_id>/edit", methods=["GET", "POST"])
@admin_required
def edit_menu_item(item_id: str):
    """Edit an existing food item, price, discount, prep time, or image."""
    repos = current_app.extensions["repos"]
    item = repos.food_items.get_food_item_by_id(item_id)
    if item is None:
        abort(404)

    all_restaurants = repos.restaurants.list_restaurants()
    categories = get_food_categories(repos.settings)
    if request.method == "POST":
        try:
            image_url = request.form.get("image_url", "").strip()
            uploaded = save_uploaded_image(
                request.files.get("image_file"),
                "foods",
                current_app.config["UPLOAD_FOLDER"],
            )
            if uploaded:
                image_url = uploaded

            old_price = item["price"]
            updated = update_food_item_admin(
                repos,
                item_id,
                restaurant_id=request.form.get("restaurant_id"),
                name=request.form.get("name"),
                category=request.form.get("category"),
                description=request.form.get("description"),
                price=request.form.get("price"),
                discounted_price=request.form.get("discounted_price"),
                image_url=image_url,
                is_veg=request.form.get("is_veg") == "on",
                is_available=request.form.get("is_available") == "on",
                prep_time_mins=request.form.get("prep_time_mins"),
                is_featured=request.form.get("is_featured") == "on",
            )
            action_name = "UPDATE_FOOD_PRICE" if updated["price"] != old_price else "UPDATE_FOOD_ITEM"
            _audit(
                action_name,
                "food_item",
                item_id,
                {"name": updated["name"], "old_price": old_price, "new_price": updated["price"]},
            )
            flash(f"Updated dish '{updated['name']}'.", "success")
            return redirect(url_for("admin.menu_items"))
        except ValueError as exc:
            flash(str(exc), "danger")

    return render_template(
        "admin/menu_item_edit.html",
        item=item,
        restaurants=all_restaurants,
        categories=categories,
    )


@admin_bp.post("/menu/<item_id>/toggle")
@admin_required
def toggle_menu_item(item_id: str):
    """Quickly toggle availability for a food item."""
    repos = current_app.extensions["repos"]
    item = repos.food_items.get_food_item_by_id(item_id)
    if item is None:
        flash("Food item not found.", "warning")
    else:
        next_state = not bool(item.get("is_available", True))
        repos.food_items.update_food_item(item_id, {"is_available": next_state})
        _audit(
            "TOGGLE_FOOD_AVAILABILITY",
            "food_item",
            item_id,
            {"name": item["name"], "is_available": next_state},
        )
        flash(
            f"'{item['name']}' marked {'available' if next_state else 'unavailable'}.",
            "info",
        )
    return redirect(url_for("admin.menu_items"))


@admin_bp.post("/menu/<item_id>/delete")
@admin_required
def delete_menu_item(item_id: str):
    """Delete a food item."""
    repos = current_app.extensions["repos"]
    existing = repos.food_items.get_food_item_by_id(item_id)
    if delete_food_item_admin(repos.food_items, item_id):
        _audit(
            "DELETE_FOOD_ITEM",
            "food_item",
            item_id,
            {"name": existing["name"] if existing else ""},
        )
        flash("Food item removed.", "info")
    else:
        flash("Food item not found.", "warning")
    return redirect(url_for("admin.menu_items"))


@admin_bp.route("/categories", methods=["GET", "POST"])
@admin_required
def categories():
    """Manage platform food categories."""
    repos = current_app.extensions["repos"]
    if request.method == "POST":
        action = request.form.get("action", "add")
        name = request.form.get("name", "")
        try:
            if action == "remove":
                remove_food_category(repos.settings, name)
                _audit("REMOVE_CATEGORY", "category", name)
                flash(f"Category '{name}' removed.", "info")
            else:
                add_food_category(repos.settings, name)
                _audit("ADD_CATEGORY", "category", name)
                flash(f"Category '{name.strip()}' added.", "success")
        except ValueError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin.categories"))

    cats = get_food_categories(repos.settings)
    return render_template("admin/categories.html", categories=cats)


@admin_bp.route("/coupons", methods=["GET", "POST"])
@admin_required
def coupons():
    """Manage promotional discount coupons."""
    repos = current_app.extensions["repos"]
    if request.method == "POST":
        try:
            created = create_coupon_admin(
                repos.coupons,
                code=request.form.get("code"),
                description=request.form.get("description"),
                discount_type=request.form.get("discount_type"),
                discount_value=request.form.get("discount_value"),
                min_order_amount=request.form.get("min_order_amount"),
                max_discount=request.form.get("max_discount"),
                expires_at=request.form.get("expires_at"),
                is_active=request.form.get("is_active") == "on",
            )
            _audit("CREATE_COUPON", "coupon", created["code"], {"value": created["discount_value"]})
            flash(f"Coupon '{created['code']}' created.", "success")
        except ValueError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin.coupons"))

    all_coupons = repos.coupons.list_coupons()
    return render_template("admin/coupons.html", coupons=all_coupons)


@admin_bp.post("/coupons/<code>/toggle")
@admin_required
def toggle_coupon(code: str):
    """Enable or disable a coupon code."""
    repos = current_app.extensions["repos"]
    coupon = repos.coupons.get_coupon_by_code(code)
    if coupon is None:
        flash("Coupon not found.", "warning")
    else:
        next_state = not bool(coupon.get("is_active", True))
        repos.coupons.update_coupon(coupon["code"], {"is_active": next_state})
        _audit("TOGGLE_COUPON", "coupon", coupon["code"], {"is_active": next_state})
        flash(f"Coupon '{coupon['code']}' {'activated' if next_state else 'paused'}.", "info")
    return redirect(url_for("admin.coupons"))


@admin_bp.post("/coupons/<code>/delete")
@admin_required
def delete_coupon(code: str):
    """Delete a coupon code."""
    repos = current_app.extensions["repos"]
    if repos.coupons.delete_coupon(code):
        _audit("DELETE_COUPON", "coupon", code.upper())
        flash("Coupon deleted.", "info")
    else:
        flash("Coupon not found.", "warning")
    return redirect(url_for("admin.coupons"))


@admin_bp.route("/settings", methods=["GET", "POST"])
@admin_required
def settings():
    """Manage platform-wide tax rate, delivery charge, and free-delivery threshold."""
    repos = current_app.extensions["repos"]
    if request.method == "POST":
        try:
            updated = update_financial_settings(
                repos.settings,
                tax_percent=request.form.get("tax_percent"),
                delivery_fee=request.form.get("delivery_fee"),
                free_delivery_threshold=request.form.get("free_delivery_threshold"),
            )
            _audit("UPDATE_FINANCIAL_SETTINGS", "settings", "pricing", updated)
            flash("Tax and delivery settings saved.", "success")
            return redirect(url_for("admin.settings"))
        except ValueError as exc:
            flash(str(exc), "danger")

    fin = get_financial_settings(repos.settings, current_app.config)
    return render_template("admin/settings.html", financial=fin)


@admin_bp.get("/employees")
@admin_required
def employees():
    """List and manage staff employee accounts."""
    repos = current_app.extensions["repos"]
    emp_list = [sanitize_user(u) for u in repos.users.list_users(role="employee")]
    all_restaurants = repos.restaurants.list_restaurants()
    rest_lookup = {r["restaurant_id"]: r["name"] for r in all_restaurants}
    return render_template(
        "admin/employees.html",
        employees=emp_list,
        restaurants=all_restaurants,
        restaurant_lookup=rest_lookup,
        employee_roles=EMPLOYEE_ROLES,
    )


@admin_bp.post("/employees/create")
@admin_required
def create_employee():
    """Create a new employee account with assigned role and restaurant."""
    repos = current_app.extensions["repos"]
    try:
        photo_url = request.form.get("profile_photo_url", "").strip()
        uploaded = save_uploaded_image(
            request.files.get("profile_photo_file"),
            "profiles",
            current_app.config["UPLOAD_FOLDER"],
        )
        if uploaded:
            photo_url = uploaded

        created = create_employee_admin(
            repos.users,
            full_name=request.form.get("full_name"),
            email=request.form.get("email"),
            phone=request.form.get("phone"),
            employee_id=request.form.get("employee_id"),
            employee_role=request.form.get("employee_role"),
            responsibilities=request.form.get("responsibilities"),
            assigned_restaurant_id=request.form.get("assigned_restaurant_id"),
            password=request.form.get("password"),
            profile_photo_url=photo_url,
            is_active=request.form.get("is_active") == "on",
        )
        _audit(
            "CREATE_EMPLOYEE",
            "employee",
            created["user_id"],
            {"employee_id": created["employee_id"], "employee_role": created["employee_role"]},
        )
        flash(f"Employee '{created['full_name']}' ({created['employee_id']}) created.", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("admin.employees"))


@admin_bp.route("/employees/<user_id>/edit", methods=["GET", "POST"])
@admin_required
def edit_employee(user_id: str):
    """Edit employee details, role, restaurant assignment, or password."""
    repos = current_app.extensions["repos"]
    emp_raw = repos.users.get_user_by_id(user_id)
    if emp_raw is None or emp_raw.get("role") != "employee":
        abort(404)

    employee = sanitize_user(emp_raw)
    all_restaurants = repos.restaurants.list_restaurants()

    if request.method == "POST":
        try:
            photo_url = request.form.get("profile_photo_url", "").strip()
            uploaded = save_uploaded_image(
                request.files.get("profile_photo_file"),
                "profiles",
                current_app.config["UPLOAD_FOLDER"],
            )
            if uploaded:
                photo_url = uploaded

            updated = update_employee_admin(
                repos.users,
                user_id,
                full_name=request.form.get("full_name"),
                phone=request.form.get("phone"),
                employee_id=request.form.get("employee_id"),
                employee_role=request.form.get("employee_role"),
                responsibilities=request.form.get("responsibilities"),
                assigned_restaurant_id=request.form.get("assigned_restaurant_id"),
                is_active=request.form.get("is_active") == "on",
                profile_photo_url=photo_url,
                new_password=request.form.get("new_password"),
            )
            _audit(
                "UPDATE_EMPLOYEE",
                "employee",
                user_id,
                {"employee_id": updated["employee_id"], "is_active": updated["is_active"]},
            )
            flash(f"Updated employee '{updated['full_name']}'.", "success")
            return redirect(url_for("admin.employees"))
        except ValueError as exc:
            flash(str(exc), "danger")

    return render_template(
        "admin/employee_edit.html",
        employee=employee,
        restaurants=all_restaurants,
        employee_roles=EMPLOYEE_ROLES,
    )


@admin_bp.post("/employees/<user_id>/toggle")
@admin_required
def toggle_employee(user_id: str):
    """Activate or deactivate an employee account."""
    repos = current_app.extensions["repos"]
    emp = repos.users.get_user_by_id(user_id)
    if emp is None or emp.get("role") != "employee":
        flash("Employee account not found.", "warning")
    else:
        next_state = not bool(emp.get("is_active", True))
        try:
            toggle_user_active_admin(
                repos.users, user_id, is_active=next_state, acting_admin_id=session["user_id"]
            )
            _audit(
                "ACTIVATE_EMPLOYEE" if next_state else "DEACTIVATE_EMPLOYEE",
                "employee",
                user_id,
                {"employee_id": emp.get("employee_id", "")},
            )
            flash(
                f"Employee '{emp['full_name']}' {'activated' if next_state else 'deactivated'}.",
                "info",
            )
        except ValueError as exc:
            flash(str(exc), "danger")
    return redirect(url_for("admin.employees"))


@admin_bp.get("/customers")
@admin_required
def customers():
    """List customer accounts with order counts and status toggle."""
    repos = current_app.extensions["repos"]
    cust_list = [sanitize_user(u) for u in repos.users.list_users(role="customer")]
    all_orders = repos.orders.list_all_orders()
    order_counts: dict[str, int] = {}
    for o in all_orders:
        order_counts[o["user_id"]] = order_counts.get(o["user_id"], 0) + 1
    return render_template(
        "admin/customers.html",
        customers=cust_list,
        order_counts=order_counts,
    )


@admin_bp.post("/customers/<user_id>/toggle")
@admin_required
def toggle_customer(user_id: str):
    """Activate or deactivate a customer account."""
    repos = current_app.extensions["repos"]
    cust = repos.users.get_user_by_id(user_id)
    if cust is None or cust.get("role") != "customer":
        flash("Customer account not found.", "warning")
    else:
        next_state = not bool(cust.get("is_active", True))
        try:
            toggle_user_active_admin(
                repos.users, user_id, is_active=next_state, acting_admin_id=session["user_id"]
            )
            _audit(
                "TOGGLE_CUSTOMER_STATUS",
                "customer",
                user_id,
                {"email": cust["email"], "is_active": next_state},
            )
            flash(
                f"Customer '{cust['full_name']}' {'activated' if next_state else 'deactivated'}.",
                "info",
            )
        except ValueError as exc:
            flash(str(exc), "danger")
    return redirect(url_for("admin.customers"))


@admin_bp.get("/orders")
@admin_required
def orders():
    """View all customer orders with status filters."""
    repos = current_app.extensions["repos"]
    status_filter = request.args.get("status", "").strip()
    if status_filter and status_filter not in ORDER_STATUSES:
        status_filter = ""
    order_list = repos.orders.list_all_orders(status=status_filter or None)
    return render_template(
        "admin/orders.html",
        orders=order_list,
        statuses=ORDER_STATUSES,
        active_status=status_filter,
    )


@admin_bp.get("/orders/<order_id>")
@admin_required
def order_detail(order_id: str):
    """Inspect a customer order, payment transaction, refunds, assignment, and status transitions."""
    repos = current_app.extensions["repos"]
    order = repos.orders.get_order_by_id(order_id)
    if order is None:
        abort(404)
    payment = repos.payments.get_payment_by_order_id(order_id)
    active_employees = [
        sanitize_user(u)
        for u in repos.users.list_users(role="employee")
        if u.get("is_active", True)
    ]
    tracking = get_tracking_payload(repos, order)
    return render_template(
        "admin/order_detail.html",
        order=order,
        payment=payment,
        employees=active_employees,
        statuses=ORDER_STATUSES,
        tracking=tracking,
        demo_partners=DEMO_DELIVERY_PARTNERS,
    )


@admin_bp.post("/orders/<order_id>/assign-partner")
@admin_required
def assign_delivery_partner_route(order_id: str):
    """Assign a simulated demo delivery partner and reject duplicate assignments."""
    repos = current_app.extensions["repos"]
    payload = request.get_json(silent=True) or dict(request.form)
    is_json = request.is_json or "application/json" in request.headers.get("Accept", "")
    partner_id = str(payload.get("partner_id", "")).strip()
    try:
        updated = assign_demo_delivery_partner(
            repos,
            current_app.config,
            order_id,
            partner_id=partner_id,
            actor=g.current_db_user,
            notifier=_active_notifier(),
            ip_address=extract_client_ip(request),
        )
        if is_json:
            return jsonify({"message": "Delivery partner assigned.", "tracking": get_tracking_payload(repos, updated)}), 200
        partner_name = (updated.get("delivery_partner") or {}).get("name", "Partner")
        flash(f"Assigned demo delivery partner {partner_name} ({updated['status']}).", "success")
    except ValueError as exc:
        if is_json:
            return jsonify({"error": str(exc)}), 400
        flash(str(exc), "danger")
    return redirect(url_for("admin.order_detail", order_id=order_id))


@admin_bp.post("/orders/<order_id>/tracking/step")
@admin_required
def advance_order_tracking_admin(order_id: str):
    """Advance the demo delivery partner along the route from Admin console."""
    repos = current_app.extensions["repos"]
    try:
        updated = advance_simulated_delivery_location(
            repos,
            current_app.config,
            order_id,
            steps_ahead=3,
            notifier=_active_notifier(),
        )
        tracking = get_tracking_payload(repos, updated)
        flash(
            f"Simulated partner moved ({tracking['route']['progress_pct']}% · {tracking['route']['distance_remaining_km']} km remaining).",
            "info",
        )
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("admin.order_detail", order_id=order_id))


@admin_bp.post("/orders/<order_id>/assign")
@admin_required
def assign_order(order_id: str):
    """Assign an active employee to fulfill/deliver an order."""
    repos = current_app.extensions["repos"]
    emp_id = request.form.get("employee_user_id", "").strip()
    try:
        assign_order_to_employee(
            repos,
            order_id=order_id,
            employee_user_id=emp_id,
            actor=g.current_db_user,
            ip_address=extract_client_ip(request),
        )
        flash("Order employee assignment updated.", "success")
    except OrderError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("admin.order_detail", order_id=order_id))


@admin_bp.post("/orders/<order_id>/status")
@admin_required
def update_order_status(order_id: str):
    """Update order status and trigger configured notifications."""
    repos = current_app.extensions["repos"]
    payload = request.get_json(silent=True) or dict(request.form)
    is_json = request.is_json or "application/json" in request.headers.get("Accept", "")
    new_status = str(payload.get("status", "")).strip()
    note = str(payload.get("note", "")).strip()

    try:
        updated = update_order_status_staff(
            repos,
            current_app.config,
            order_id,
            new_status,
            actor=g.current_db_user,
            note=note,
            notifier=_active_notifier(),
            ip_address=extract_client_ip(request),
        )
        if is_json:
            return jsonify({"message": f"Order updated to {updated['status']}.", "tracking": get_tracking_payload(repos, updated)}), 200
        flash(f"Order #{order_id[:8].upper()} updated to {updated['status']}.", "success")
        if updated["status"] in SNS_NOTIFICATION_STATUSES and updated.get("notification_log"):
            latest_notif = updated["notification_log"][-1]
            if latest_notif.get("status") in {"failed", "misconfigured"}:
                flash(
                    f"Notification warning: {latest_notif.get('detail', 'SNS delivery failed.')}",
                    "warning",
                )
    except OrderError as exc:
        if is_json:
            return jsonify({"error": str(exc)}), 400
        flash(str(exc), "danger")

    return_to = str(payload.get("return_to", "")).strip()
    if is_safe_redirect_url(return_to) and return_to.startswith("/admin"):
        return redirect(return_to)
    return redirect(url_for("admin.order_detail", order_id=order_id))


@admin_bp.get("/payments")
@admin_required
def payments():
    """View all payment transactions and refund statuses."""
    repos = current_app.extensions["repos"]
    status_filter = request.args.get("status", "").strip()
    payment_list = repos.payments.list_all_payments(status=status_filter or None)
    return render_template(
        "admin/payments.html",
        payments=payment_list,
        active_status=status_filter,
    )


@admin_bp.post("/orders/<order_id>/refund")
@admin_required
def refund_order(order_id: str):
    """Initiate or complete a customer refund for a Paid order."""
    repos = current_app.extensions["repos"]
    action = request.form.get("action", "pending")
    reason = request.form.get("reason", "").strip()
    try:
        updated = process_refund_admin(
            repos,
            order_id=order_id,
            action=action,
            reason=reason,
            actor=g.current_db_user,
            ip_address=extract_client_ip(request),
            config=current_app.config,
            razorpay_client_factory=current_app.extensions.get("razorpay_client_factory"),
        )
        flash(f"Payment updated: {updated['status']}.", "success")
    except (PaymentError, PermissionError) as exc:
        flash(str(exc), "danger")
    return redirect(url_for("admin.order_detail", order_id=order_id))


@admin_bp.get("/audit-logs")
@admin_required
def audit_logs():
    """Inspect administrative and staff audit logs."""
    repos = current_app.extensions["repos"]
    role_filter = request.args.get("actor_role", "").strip()
    logs = repos.audit_logs.list_audit_logs(limit=200, actor_role=role_filter or None)
    return render_template("admin/audit_logs.html", logs=logs, active_role=role_filter)
