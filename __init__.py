"""Flask application factory and core extension registration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from flask import Flask, jsonify, render_template, request, session
from werkzeug.middleware.proxy_fix import ProxyFix

from app.aws.clients import create_dynamodb_client
from app.aws.dynamodb_setup import ensure_dynamodb_tables
from app.aws.sns_notifier import create_order_notifier
from app.config import Config
from app.extensions import csrf
from app.repositories import build_repositories
from app.routes.admin import admin_bp
from app.routes.auth import auth_bp
from app.routes.cart import cart_bp
from app.routes.employee import employee_bp
from app.routes.main import main_bp
from app.routes.orders import orders_bp
from app.services.seed_service import bootstrap_first_deployment
from app.services.payment_service import currency_symbol_for
from app.services.settings_service import get_food_categories
from app.utils.rate_limiter import SlidingWindowRateLimiter


def _wants_json() -> bool:
    if request.path.startswith("/api/"):
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept and "text/html" not in accept


def _register_error_handlers(app: Flask) -> None:
    @app.errorhandler(400)
    def bad_request(error: Any):
        message = getattr(error, "description", "Invalid request.")
        if _wants_json():
            return jsonify({"error": message}), 400
        return render_template("errors/400.html", message=message), 400

    @app.errorhandler(403)
    def forbidden(error: Any):
        message = "You do not have permission to access this resource."
        if _wants_json():
            return jsonify({"error": message}), 403
        return render_template("errors/403.html", message=message), 403

    @app.errorhandler(404)
    def not_found(error: Any):
        message = "The requested resource could not be found."
        if _wants_json():
            return jsonify({"error": message}), 404
        return render_template("errors/404.html", message=message), 404

    @app.errorhandler(413)
    def payload_too_large(error: Any):
        message = "Uploaded file is too large (max 4 MB request size)."
        if _wants_json():
            return jsonify({"error": message}), 413
        return render_template("errors/400.html", message=message), 413

    @app.errorhandler(429)
    def too_many_requests(error: Any):
        message = "Too many requests. Please slow down and try again shortly."
        if _wants_json():
            return jsonify({"error": message}), 429
        return render_template("errors/400.html", message=message), 429

    @app.errorhandler(500)
    def internal_error(error: Any):
        app.logger.exception("Unhandled server error: %s", error)
        message = "An unexpected server error occurred. Please try again later."
        if _wants_json():
            return jsonify({"error": message}), 500
        return render_template("errors/500.html", message=message), 500


def _register_security_headers(app: Flask) -> None:
    @app.after_request
    def set_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response


def _register_context_processors(app: Flask) -> None:
    @app.context_processor
    def inject_global_template_vars() -> dict[str, Any]:
        repos = app.extensions["repos"]
        current_user = None
        if session.get("user_id"):
            current_user = {
                "user_id": session.get("user_id"),
                "full_name": session.get("user_name", "Customer"),
                "email": session.get("user_email", ""),
                "role": session.get("user_role", "customer"),
            }
        cart_items = session.get("cart", {}).get("items", [])
        cart_count = sum(int(item.get("quantity", 0)) for item in cart_items)
        active_tracking_order_id = None
        if current_user and current_user["role"] == "customer":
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
            for order in repos.orders.list_orders_by_user(current_user["user_id"]):
                if order.get("status") in active_statuses:
                    active_tracking_order_id = order["order_id"]
                    break
        return {
            "current_user": current_user,
            "cart_count": cart_count,
            "active_tracking_order_id": active_tracking_order_id,
            "food_categories": get_food_categories(repos.settings),
        }


def _register_template_filters(app: Flask) -> None:
    status_class_map = {
        "Placed": "status-pending",
        "Pending": "status-pending",
        "Pending Payment": "status-pending",
        "Initiated": "status-pending",
        "Confirmed": "status-confirmed",
        "Preparing": "status-preparing",
        "Ready for Pickup": "status-ready",
        "Partner Assigned": "status-ready",
        "Picked Up": "status-out",
        "Out for Delivery": "status-out",
        "Delivered": "status-delivered",
        "Paid": "status-delivered",
        "Cancelled": "status-cancelled",
        "Payment Failed": "status-cancelled",
        "Failed": "status-cancelled",
        "Refund Pending": "status-refund-pending",
        "Refunded": "status-refunded",
    }

    @app.template_filter("format_dt")
    def format_dt(iso_str: str | None) -> str:
        if not iso_str:
            return ""
        try:
            dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
            return dt.strftime("%b %d, %Y · %H:%M UTC")
        except ValueError:
            return str(iso_str)

    @app.template_filter("status_badge")
    def status_badge(status: str | None) -> str:
        return status_class_map.get(status or "", "status-pending")

    @app.template_filter("currency_sym")
    def currency_sym(currency: str | None = "USD") -> str:
        return currency_symbol_for(currency)

    @app.template_filter("money")
    def format_money(amount: float | int | None, currency: str | None = "USD") -> str:
        sym = currency_symbol_for(currency)
        try:
            val = float(amount or 0.0)
        except (TypeError, ValueError):
            val = 0.0
        return f"{sym}{val:.2f}"


def create_app(config_override: type[Any] | Mapping[str, Any] | None = None) -> Flask:
    """Create and configure the Flask application."""
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(Config)

    if config_override is not None:
        if isinstance(config_override, Mapping):
            app.config.from_mapping(config_override)
        else:
            app.config.from_object(config_override)

    log_level_name = str(app.config.get("LOG_LEVEL", "INFO")).upper()
    log_level = (
        logging.DEBUG
        if app.config.get("DEBUG")
        else getattr(logging, log_level_name, logging.INFO)
    )
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    if app.config.get("TRUST_PROXY"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)  # type: ignore[method-assign]

    csrf.init_app(app)
    app.extensions["repos"] = build_repositories(app.config)
    app.extensions["order_notifier"] = create_order_notifier(app.config)
    app.extensions["rate_limiter"] = SlidingWindowRateLimiter()
    app.extensions.setdefault("razorpay_client_factory", None)

    _initialize_database_if_enabled(app)

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(cart_bp)
    app.register_blueprint(orders_bp)
    app.register_blueprint(employee_bp)
    app.register_blueprint(admin_bp)
    _register_context_processors(app)
    _register_template_filters(app)
    _register_error_handlers(app)
    _register_security_headers(app)

    return app


def _initialize_database_if_enabled(app: Flask) -> None:
    """Safely ensure DynamoDB tables and/or initial seed when explicitly opted-in via config."""
    if app.config.get("TESTING"):
        return
    auto_tables = bool(app.config.get("AUTO_CREATE_TABLES", False))
    auto_seed = bool(app.config.get("AUTO_SEED_ON_START", False))
    if not auto_tables and not auto_seed:
        return

    repos = app.extensions["repos"]
    if auto_tables and repos.backend_name == "dynamodb":
        try:
            if repos.health_check().get("status") != "ok":
                client = create_dynamodb_client(app.config)
                ensure_dynamodb_tables(client, app.config, wait_for_active=True)
        except Exception as exc:
            app.logger.error("Startup DynamoDB initialization skipped/failed (%s).", type(exc).__name__)
            raise

    if auto_seed:
        bootstrap_first_deployment(repos, app.config)
