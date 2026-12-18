"""Authentication and strict role-based access control (RBAC) decorators."""

from __future__ import annotations

from functools import wraps
from typing import Any, Callable

from flask import abort, current_app, flash, g, jsonify, redirect, request, session, url_for


def _wants_json_response() -> bool:
    if request.path.startswith("/api/"):
        return True
    if request.is_json:
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept and "text/html" not in accept


def _load_active_session_user() -> dict[str, Any] | None:
    user_id = session.get("user_id")
    if not user_id:
        return None
    repos = current_app.extensions["repos"]
    user = repos.users.get_user_by_id(user_id)
    if user is None or not user.get("is_active", True):
        session.clear()
        return None
    # Keep session role/name synchronized with authoritative database record
    session["user_role"] = user.get("role", "customer")
    session["user_name"] = user.get("full_name", "")
    g.current_db_user = user
    return user


def _login_endpoint_for_roles(roles: tuple[str, ...]) -> str:
    if roles == ("admin",):
        return "admin.login"
    if roles == ("employee",):
        return "employee.login"
    return "auth.login"


def roles_required(*allowed_roles: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Require an active authenticated user holding one of the allowed backend roles."""

    def decorator(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            user = _load_active_session_user()
            if user is None:
                if _wants_json_response():
                    return jsonify({"error": "Authentication required."}), 401
                flash("Please sign in with an authorized account to continue.", "warning")
                endpoint = _login_endpoint_for_roles(allowed_roles)
                return redirect(url_for(endpoint, next=request.full_path.rstrip("?")))

            if allowed_roles and user.get("role") not in allowed_roles:
                if _wants_json_response():
                    return jsonify({"error": "Insufficient role permissions."}), 403
                abort(403)

            return view(*args, **kwargs)

        return wrapped

    return decorator


def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Require any active authenticated user session."""
    return roles_required()(view)


def customer_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Require an active authenticated customer account."""
    return roles_required("customer")(view)


def employee_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Require an active authenticated employee account."""
    return roles_required("employee")(view)


def admin_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Require an active authenticated administrator account."""
    return roles_required("admin")(view)
