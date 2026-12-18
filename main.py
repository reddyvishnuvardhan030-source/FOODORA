"""Core public routes: homepage, restaurant catalog, menus, and health."""

from __future__ import annotations

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)

from app.services.catalog_service import (
    add_food_item_review,
    get_featured_catalog,
    get_restaurant_menu,
    search_restaurants_and_dishes,
)
from app.services.payment_service import get_razorpay_mode, is_razorpay_configured
from app.services.settings_service import get_food_categories
from app.services.tracking_service import get_tracking_payload, resolve_restaurant_coords
from app.utils.decorators import customer_required

main_bp = Blueprint("main", __name__)


def _customer_favorite_sets() -> tuple[set[str], set[str]]:
    uid = session.get("user_id")
    if not uid:
        return set(), set()
    repos = current_app.extensions["repos"]
    user = repos.users.get_user_by_id(uid)
    if user is None:
        return set(), set()
    return (
        set(user.get("favorite_restaurants") or []),
        set(user.get("favorite_items") or []),
    )


@main_bp.get("/favicon.ico")
def favicon():
    """Serve the application icon directly so browsers do not log 404 on /favicon.ico."""
    return current_app.send_static_file("img/favicon.svg")


@main_bp.get("/uploads/<path:filename>")
def uploaded_media(filename: str):
    """Serve uploaded files cleanly when UPLOAD_FOLDER points outside app/static/uploads."""
    return send_from_directory(current_app.config["UPLOAD_FOLDER"], filename)


@main_bp.get("/")
def index():
    """Customer homepage with banners, categories, featured kitchens, and featured dishes."""
    repos = current_app.extensions["repos"]
    categories = get_food_categories(repos.settings)
    featured = get_featured_catalog(
        repos.restaurants, repos.food_items, limit=12, categories=categories
    )
    fav_rests, fav_items = _customer_favorite_sets()
    return render_template(
        "main/index.html",
        backend="local_sqlite" if repos.backend_name == "local" else repos.backend_name,
        sns_enabled=bool(current_app.config.get("SNS_ENABLED", False)),
        featured_restaurants=featured["restaurants"],
        featured_dishes=featured["dishes"],
        fav_rests=fav_rests,
        fav_items=fav_items,
    )


@main_bp.get("/restaurants")
def restaurants():
    """Searchable restaurant and food item discovery with cuisine, category, and diet filters."""
    repos = current_app.extensions["repos"]
    query = request.args.get("q", "").strip()
    cuisine = request.args.get("cuisine", "").strip()
    category = request.args.get("category", "").strip()
    diet = request.args.get("diet", "").strip().lower()
    if request.args.get("veg") == "1" and not diet:
        diet = "veg"
    if diet not in {"veg", "nonveg"}:
        diet = ""
    categories = get_food_categories(repos.settings)

    results = search_restaurants_and_dishes(
        repos.restaurants,
        repos.food_items,
        query=query,
        cuisine=cuisine,
        category=category,
        diet=diet,
        categories=categories,
    )
    fav_rests, fav_items = _customer_favorite_sets()
    return render_template(
        "main/restaurants.html",
        restaurants=results["restaurants"],
        dishes=results["dishes"],
        cuisines=results["cuisines"],
        categories=results["categories"],
        active_query=query,
        active_cuisine=cuisine,
        active_category=category,
        active_diet=diet,
        fav_rests=fav_rests,
        fav_items=fav_items,
    )


@main_bp.get("/restaurants/<restaurant_id>")
def restaurant_detail(restaurant_id: str):
    """Restaurant detail page with categorized food menu and filter controls."""
    repos = current_app.extensions["repos"]
    category = request.args.get("category", "").strip()
    search = request.args.get("q", "").strip()
    diet = request.args.get("diet", "").strip().lower()
    veg_only = request.args.get("veg") == "1" or diet == "veg"
    if diet not in {"veg", "nonveg"}:
        diet = "veg" if veg_only else ""

    menu_data = get_restaurant_menu(
        repos.restaurants,
        repos.food_items,
        restaurant_id,
        category=category,
        search=search,
        veg_only=veg_only,
        diet=diet,
    )
    if menu_data is None:
        abort(404)

    fav_rests, fav_items = _customer_favorite_sets()
    return render_template(
        "main/restaurant_detail.html",
        restaurant=menu_data["restaurant"],
        menu_by_category=menu_data["menu_by_category"],
        menu_categories=menu_data["menu_categories"],
        active_category=category,
        active_search=search,
        veg_only=veg_only,
        active_diet=diet,
        fav_rests=fav_rests,
        fav_items=fav_items,
    )


@main_bp.post("/restaurants/<restaurant_id>/dishes/<item_id>/review")
@customer_required
def review_dish(restaurant_id: str, item_id: str):
    """Record a verified customer review and recompute dish rating from actual reviews."""
    repos = current_app.extensions["repos"]
    item = repos.food_items.get_food_item_by_id(item_id)
    if item is None or item.get("restaurant_id") != restaurant_id:
        abort(404)
    try:
        add_food_item_review(
            repos.food_items,
            item_id=item_id,
            user_id=session["user_id"],
            user_name=session.get("user_name", "Customer"),
            rating=request.form.get("rating"),
            comment=request.form.get("comment"),
        )
        flash(f"Thank you for reviewing '{item['name']}'.", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("main.restaurant_detail", restaurant_id=restaurant_id))


@main_bp.get("/delivery-map")
def delivery_map():
    """Interactive Leaflet overview of all Savorya kitchens and active customer delivery route."""
    repos = current_app.extensions["repos"]
    active_restaurants = [r for r in repos.restaurants.list_restaurants() if r.get("is_active", True)]
    kitchen_pins = [
        {
            "restaurant_id": r["restaurant_id"],
            "name": r["name"],
            "cuisine": r.get("cuisine", ""),
            "address": r.get("address", ""),
            "phone": r.get("phone", ""),
            "delivery_time_mins": r.get("delivery_time_mins", 25),
            "coords": resolve_restaurant_coords(
                r, {"restaurant_id": r["restaurant_id"], "restaurant_name": r["name"]}
            ),
        }
        for r in active_restaurants
    ]

    active_tracking = None
    uid = session.get("user_id")
    if uid and session.get("user_role") == "customer":
        customer_orders = repos.orders.list_orders_by_user(uid)
        in_flight = {
            "Placed",
            "Pending",
            "Confirmed",
            "Preparing",
            "Ready for Pickup",
            "Partner Assigned",
            "Picked Up",
            "Out for Delivery",
        }
        chosen = next((o for o in customer_orders if o.get("status") in in_flight), None)
        if chosen is not None:
            active_tracking = get_tracking_payload(repos, chosen)

    return render_template(
        "main/delivery_map.html",
        kitchen_pins=kitchen_pins,
        active_tracking=active_tracking,
    )


@main_bp.get("/support")
def support():
    """Customer Help & Support center backed by real platform policies and kitchen directory."""
    repos = current_app.extensions["repos"]
    active_restaurants = [r for r in repos.restaurants.list_restaurants() if r.get("is_active", True)]
    recent_orders = []
    if session.get("user_id") and session.get("user_role") == "customer":
        recent_orders = repos.orders.list_orders_by_user(session["user_id"])[:3]
    return render_template(
        "main/support.html",
        restaurants=active_restaurants,
        recent_orders=recent_orders,
    )


@main_bp.get("/health")
def health():
    """Verify application, storage backend, payment gateway mode, and notification readiness."""
    repos = current_app.extensions["repos"]
    storage_status = dict(repos.health_check())
    sns_enabled = bool(current_app.config.get("SNS_ENABLED", False))
    sns_topic_configured = bool(current_app.config.get("SNS_TOPIC_ARN", "").strip())
    is_prod = str(current_app.config.get("FLASK_ENV", "development")).strip().lower() == "production"

    is_healthy = storage_status.get("status") == "ok"
    if not is_healthy and storage_status.get("error"):
        current_app.logger.error("Storage health check failed: %s", storage_status.get("error"))
    if is_prod:
        sanitized_storage: dict[str, Any] = {
            "backend": storage_status.get("backend", repos.backend_name),
            "status": storage_status.get("status", "error"),
        }
        if "tables" in storage_status:
            sanitized_storage["tables_active"] = sum(
                1 for st in storage_status["tables"].values() if st == "ACTIVE"
            )
            sanitized_storage["tables_total"] = len(storage_status["tables"])
        if not is_healthy:
            sanitized_storage["error"] = "Database connectivity check failed."
        storage_payload = sanitized_storage
    else:
        storage_payload = storage_status

    payload = {
        "status": "healthy" if is_healthy else "degraded",
        "environment": current_app.config.get("FLASK_ENV", "development"),
        "storage": storage_payload,
        "payment_gateway": (
            "razorpay" if is_razorpay_configured(current_app.config) else (
                "cod_only" if is_prod else current_app.config.get("PAYMENT_GATEWAY_MODE", "sandbox")
            )
        ),
        "razorpay": {
            "configured": is_razorpay_configured(current_app.config),
            "mode": get_razorpay_mode(current_app.config),
        },
        "notifications": {
            "provider": "aws_sns" if sns_enabled else "disabled",
            "sns_enabled": sns_enabled,
            "topic_configured": sns_topic_configured,
        },
    }
    return jsonify(payload), 200 if is_healthy else 503
