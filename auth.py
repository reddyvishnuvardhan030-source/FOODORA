"""Customer authentication, profile, saved addresses, favorites, and payment history routes."""

from __future__ import annotations

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from app.services.auth_service import (
    AuthenticationError,
    add_customer_address,
    authenticate_user,
    change_user_password,
    clear_user_session,
    delete_customer_address,
    establish_user_session,
    register_customer,
    sanitize_user,
    set_default_customer_address,
    toggle_customer_favorite,
    update_customer_address,
    update_customer_profile,
)
from app.utils.decorators import customer_required, login_required
from app.utils.rate_limiter import rate_limit
from app.utils.uploads import save_uploaded_image
from app.utils.validators import is_safe_redirect_url

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")


@auth_bp.route("/register", methods=["GET", "POST"])
@rate_limit("auth_register")
def register():
    """Customer account registration preserving checkout redirect intent."""
    raw_next = (request.args.get("next") or request.form.get("next") or "").strip()
    safe_next = raw_next if is_safe_redirect_url(raw_next) else ""
    if session.get("user_id"):
        if safe_next:
            return redirect(safe_next)
        if session.get("cart", {}).get("items"):
            return redirect(url_for("orders.checkout"))
        return redirect(url_for("main.index"))

    form_data: dict[str, str] = {}
    if request.method == "POST":
        form_data = {
            "full_name": request.form.get("full_name", "").strip(),
            "email": request.form.get("email", "").strip(),
            "phone": request.form.get("phone", "").strip(),
            "address": request.form.get("address", "").strip(),
        }
        repos = current_app.extensions["repos"]
        try:
            user = register_customer(
                repos.users,
                full_name=form_data["full_name"],
                email=form_data["email"],
                phone=form_data["phone"],
                address=form_data["address"],
                password=request.form.get("password"),
                confirm_password=request.form.get("confirm_password"),
            )
            establish_user_session(session, user, remember=True)
            flash(f"Welcome to Savorya, {user['full_name']}! Your account is ready.", "success")
            if safe_next:
                return redirect(safe_next)
            if not raw_next and session.get("cart", {}).get("items"):
                return redirect(url_for("orders.checkout"))
            return redirect(url_for("main.index"))
        except ValueError as exc:
            flash(str(exc), "danger")

    return render_template("auth/register.html", form_data=form_data, next_url=safe_next)


@auth_bp.route("/login", methods=["GET", "POST"])
@rate_limit("auth_login")
def login():
    """Customer portal sign-in preserving checkout redirect intent."""
    raw_next = (request.args.get("next") or request.form.get("next") or "").strip()
    safe_next = raw_next if is_safe_redirect_url(raw_next) else ""
    if session.get("user_id"):
        role = session.get("user_role")
        if role == "admin":
            return redirect(url_for("admin.dashboard"))
        if role == "employee":
            return redirect(url_for("employee.dashboard"))
        if safe_next:
            return redirect(safe_next)
        if session.get("cart", {}).get("items"):
            return redirect(url_for("orders.checkout"))
        return redirect(url_for("main.index"))

    email_value = ""
    if request.method == "POST":
        email_value = request.form.get("email", "").strip()
        remember = request.form.get("remember") == "on"
        repos = current_app.extensions["repos"]
        try:
            user = authenticate_user(
                repos.users,
                email=email_value,
                password=request.form.get("password"),
                required_role="customer",
            )
            has_cart = bool(session.get("cart", {}).get("items"))
            establish_user_session(session, user, remember=(remember or has_cart))
            flash(f"Welcome back, {user['full_name']}!", "success")
            if safe_next:
                return redirect(safe_next)
            if not raw_next and has_cart:
                return redirect(url_for("orders.checkout"))
            return redirect(url_for("main.index"))
        except AuthenticationError as exc:
            flash(str(exc), "danger")

    return render_template("auth/login.html", email_value=email_value, next_url=safe_next)


@auth_bp.post("/logout")
def logout():
    """Terminate the current authenticated session via CSRF-protected POST."""
    clear_user_session(session)
    flash("You have been signed out safely.", "info")
    return redirect(url_for("main.index"))


@auth_bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    """Customer profile, photo upload, address book, favorites, payment history & password."""
    repos = current_app.extensions["repos"]
    user_id = session["user_id"]
    raw_user = repos.users.get_user_by_id(user_id)
    if raw_user is None:
        clear_user_session(session)
        flash("Your session expired. Please sign in again.", "warning")
        return redirect(url_for("auth.login"))

    if raw_user.get("role") == "employee":
        return redirect(url_for("employee.profile"))

    user = sanitize_user(raw_user)

    if request.method == "POST":
        action = request.form.get("action", "profile")
        if action == "password":
            try:
                change_user_password(
                    repos.users,
                    user_id,
                    current_password=request.form.get("current_password"),
                    new_password=request.form.get("new_password"),
                    confirm_password=request.form.get("confirm_password"),
                )
                flash("Your password has been updated securely.", "success")
                return redirect(url_for("auth.profile"))
            except (AuthenticationError, ValueError) as exc:
                flash(str(exc), "danger")
        elif action == "add_address":
            try:
                add_customer_address(
                    repos.users,
                    user_id,
                    label=request.form.get("label"),
                    address=request.form.get("new_address"),
                    make_default=request.form.get("make_default") == "on",
                )
                flash("Delivery address added to your address book.", "success")
                return redirect(url_for("auth.profile"))
            except ValueError as exc:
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
                updated = update_customer_profile(
                    repos.users,
                    user_id,
                    full_name=request.form.get("full_name"),
                    phone=request.form.get("phone"),
                    address=request.form.get("address"),
                    profile_photo_url=photo_url,
                )
                session["user_name"] = updated["full_name"]
                flash("Profile details saved.", "success")
                return redirect(url_for("auth.profile"))
            except ValueError as exc:
                flash(str(exc), "danger")

    # Resolve favorites & payments for profile dashboard
    fav_restaurants = []
    for rid in user.get("favorite_restaurants", []):
        r = repos.restaurants.get_restaurant_by_id(rid)
        if r is not None and r.get("is_active", True):
            fav_restaurants.append(r)

    fav_items = []
    for iid in user.get("favorite_items", []):
        item = repos.food_items.get_food_item_by_id(iid)
        if item is not None:
            fav_items.append(item)

    payments = repos.payments.list_payments_by_user(user_id)
    orders = repos.orders.list_orders_by_user(user_id)

    return render_template(
        "auth/profile.html",
        user=user,
        fav_restaurants=fav_restaurants,
        fav_items=fav_items,
        payments=payments,
        orders=orders[:10],
    )


@auth_bp.post("/addresses/add")
@customer_required
def add_address_route():
    """Add a saved delivery address (used from Customer Dashboard or Checkout)."""
    payload = request.get_json(silent=True) or dict(request.form)
    is_json = request.is_json or "application/json" in request.headers.get("Accept", "")
    repos = current_app.extensions["repos"]
    try:
        updated = add_customer_address(
            repos.users,
            session["user_id"],
            label=payload.get("label"),
            address=payload.get("address") or payload.get("new_address"),
            make_default=bool(payload.get("make_default") in (True, "on", "true", "1")),
        )
        if is_json:
            return jsonify({"saved_addresses": updated["saved_addresses"], "default_address": updated["address"]}), 200
        flash("Delivery address added.", "success")
    except ValueError as exc:
        if is_json:
            return jsonify({"error": str(exc)}), 400
        flash(str(exc), "danger")
    return redirect(
        request.form.get("return_to")
        if is_safe_redirect_url(request.form.get("return_to"))
        else url_for("auth.profile")
    )


@auth_bp.post("/addresses/<address_id>/edit")
@customer_required
def edit_address_route(address_id: str):
    """Edit an existing saved delivery address from Profile or Checkout."""
    payload = request.get_json(silent=True) or dict(request.form)
    is_json = request.is_json or "application/json" in request.headers.get("Accept", "")
    repos = current_app.extensions["repos"]
    try:
        updated = update_customer_address(
            repos.users,
            session["user_id"],
            address_id,
            label=payload.get("label"),
            address=payload.get("address") or payload.get("new_address"),
            make_default=bool(payload.get("make_default") in (True, "on", "true", "1")),
        )
        if is_json:
            return jsonify({"saved_addresses": updated["saved_addresses"], "default_address": updated["address"]}), 200
        flash("Delivery address updated.", "success")
    except ValueError as exc:
        if is_json:
            return jsonify({"error": str(exc)}), 400
        flash(str(exc), "danger")
    return redirect(
        request.form.get("return_to")
        if is_safe_redirect_url(request.form.get("return_to"))
        else url_for("auth.profile")
    )


@auth_bp.post("/addresses/<address_id>/default")
@customer_required
def set_default_address(address_id: str):
    """Mark a saved address as default for checkout."""
    repos = current_app.extensions["repos"]
    try:
        set_default_customer_address(repos.users, session["user_id"], address_id)
        flash("Default delivery address updated.", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("auth.profile"))


@auth_bp.post("/addresses/<address_id>/delete")
@customer_required
def delete_address(address_id: str):
    """Remove a saved address."""
    repos = current_app.extensions["repos"]
    try:
        delete_customer_address(repos.users, session["user_id"], address_id)
        flash("Saved address removed.", "info")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("auth.profile"))


@auth_bp.post("/favorites/toggle")
@customer_required
def toggle_favorite_route():
    """JSON or form endpoint to bookmark/unbookmark a restaurant or food item."""
    payload = request.get_json(silent=True) or dict(request.form)
    kind = str(payload.get("kind", "")).strip().lower()
    target_id = str(payload.get("target_id", "")).strip()
    if kind not in {"restaurant", "item"} or not target_id:
        return jsonify({"error": "Invalid favorite request."}), 400

    repos = current_app.extensions["repos"]
    if kind == "restaurant" and repos.restaurants.get_restaurant_by_id(target_id) is None:
        return jsonify({"error": "Restaurant not found."}), 404
    if kind == "item" and repos.food_items.get_food_item_by_id(target_id) is None:
        return jsonify({"error": "Food item not found."}), 404

    added, updated_user = toggle_customer_favorite(
        repos.users, session["user_id"], kind=kind, target_id=target_id
    )
    if request.is_json or request.headers.get("Accept", "").startswith("application/json"):
        return (
            jsonify(
                {
                    "favorited": added,
                    "kind": kind,
                    "target_id": target_id,
                    "message": "Added to favorites." if added else "Removed from favorites.",
                    "total_favorites": len(updated_user["favorite_restaurants"])
                    + len(updated_user["favorite_items"]),
                }
            ),
            200,
        )
    flash("Added to favorites." if added else "Removed from favorites.", "info")
    return redirect(request.referrer or url_for("auth.profile"))
