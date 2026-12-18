"""Phase 2 tests: homepage, customer auth flows, CSRF, open-redirect safety, and profile."""

from __future__ import annotations

import re

from app import create_app
from app.config import TestingConfig
from app.utils.validators import is_safe_redirect_url


def test_homepage_renders_enterprise_sections(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"Savorya" in resp.data
    assert b"Popular Food Categories" in resp.data
    assert b"Artisan Pizzas" in resp.data
    assert b"Sign In" in resp.data


def test_customer_registration_hashes_password_and_logs_in(client, repos):
    reg_page = client.get("/auth/register")
    assert reg_page.status_code == 200
    assert b"Create your account" in reg_page.data

    resp = client.post(
        "/auth/register",
        data={
            "full_name": "Maya Lin",
            "email": "Maya@Example.com",
            "phone": "+1 555-0190",
            "address": "742 Evergreen Terrace",
            "password": "StrongPassword123",
            "confirm_password": "StrongPassword123",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Maya Lin" in resp.data

    user = repos.users.get_user_by_email("maya@example.com")
    assert user is not None
    assert user["password_hash"] != "StrongPassword123"
    assert user["role"] == "customer"

    # Duplicate registration fails gracefully
    dup_resp = client.post(
        "/auth/logout",
        follow_redirects=True,
    )
    assert dup_resp.status_code == 200

    dup_reg = client.post(
        "/auth/register",
        data={
            "full_name": "Maya Lin",
            "email": "maya@example.com",
            "phone": "+1 555-0190",
            "address": "742 Evergreen Terrace",
            "password": "StrongPassword123",
            "confirm_password": "StrongPassword123",
        },
        follow_redirects=True,
    )
    assert dup_reg.status_code == 200
    assert b"already registered" in dup_reg.data


def test_login_logout_and_open_redirect_protection(client):
    # Register first
    client.post(
        "/auth/register",
        data={
            "full_name": "Liam Carter",
            "email": "liam@example.com",
            "phone": "+1 555-0122",
            "address": "10 Downing St",
            "password": "LiamPassword123",
            "confirm_password": "LiamPassword123",
        },
    )
    # Logout requires POST
    assert client.get("/auth/logout").status_code == 405
    client.post("/auth/logout")

    # Wrong password rejected
    bad_resp = client.post(
        "/auth/login",
        data={"email": "liam@example.com", "password": "WrongPassword"},
        follow_redirects=True,
    )
    assert bad_resp.status_code == 200
    assert b"Invalid email or password." in bad_resp.data

    # External redirect must be ignored
    malicious_login = client.post(
        "/auth/login?next=https://evil.example.com",
        data={"email": "liam@example.com", "password": "LiamPassword123"},
        follow_redirects=False,
    )
    assert malicious_login.status_code == 302
    assert malicious_login.headers["Location"].endswith("/")

    client.post("/auth/logout")

    # Safe internal redirect is honored
    safe_login = client.post(
        "/auth/login?next=/auth/profile",
        data={"email": "liam@example.com", "password": "LiamPassword123"},
        follow_redirects=False,
    )
    assert safe_login.status_code == 302
    assert safe_login.headers["Location"].endswith("/auth/profile")

    assert is_safe_redirect_url("/auth/profile") is True
    assert is_safe_redirect_url("//evil.com") is False
    assert is_safe_redirect_url("https://evil.com") is False


def test_profile_requires_login_and_updates_details_and_password(client):
    # Anonymous user redirected to login
    unauth = client.get("/auth/profile", follow_redirects=False)
    assert unauth.status_code == 302
    assert "/auth/login" in unauth.headers["Location"]

    client.post(
        "/auth/register",
        data={
            "full_name": "Nora Reed",
            "email": "nora@example.com",
            "phone": "+1 555-0188",
            "address": "500 Broadway",
            "password": "InitialPassword1",
            "confirm_password": "InitialPassword1",
        },
    )

    profile_update = client.post(
        "/auth/profile",
        data={
            "action": "profile",
            "full_name": "Nora Reed-Hayes",
            "phone": "+1 555-9999",
            "address": "600 Broadway Apt 9",
        },
        follow_redirects=True,
    )
    assert profile_update.status_code == 200
    assert b"Nora Reed-Hayes" in profile_update.data
    assert b"600 Broadway Apt 9" in profile_update.data

    # Wrong current password rejected
    bad_pw = client.post(
        "/auth/profile",
        data={
            "action": "password",
            "current_password": "WrongCurrentPassword",
            "new_password": "UpdatedPassword2",
            "confirm_password": "UpdatedPassword2",
        },
        follow_redirects=True,
    )
    assert b"Current password is incorrect." in bad_pw.data

    # Correct password change succeeds and works on re-login
    good_pw = client.post(
        "/auth/profile",
        data={
            "action": "password",
            "current_password": "InitialPassword1",
            "new_password": "UpdatedPassword2",
            "confirm_password": "UpdatedPassword2",
        },
        follow_redirects=True,
    )
    assert b"updated securely" in good_pw.data

    client.post("/auth/logout")
    relogin = client.post(
        "/auth/login",
        data={"email": "nora@example.com", "password": "UpdatedPassword2"},
        follow_redirects=True,
    )
    assert b"Welcome back, Nora Reed-Hayes!" in relogin.data


def test_csrf_enforced_on_auth_forms(tmp_path):
    class CsrfTestConfig(TestingConfig):
        WTF_CSRF_ENABLED = True
        LOCAL_DB_PATH = str(tmp_path / "csrf_test.db")

    csrf_app = create_app(CsrfTestConfig)
    csrf_client = csrf_app.test_client()

    # Missing CSRF token rejected with 400
    no_token = csrf_client.post(
        "/auth/login",
        data={"email": "someone@example.com", "password": "Password123"},
    )
    assert no_token.status_code == 400

    # Valid CSRF token accepted
    login_page = csrf_client.get("/auth/login")
    match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', login_page.data)
    assert match is not None
    token = match.group(1).decode("utf-8")

    with_token = csrf_client.post(
        "/auth/login",
        data={
            "csrf_token": token,
            "email": "someone@example.com",
            "password": "Password123",
        },
    )
    assert with_token.status_code == 200
    assert b"Invalid email or password." in with_token.data


def test_case_insensitive_db_email_lookup_and_malformed_hash_guard(client, repos):
    """Mixed-case/padded DB emails must still authenticate cleanly, and malformed hashes must not crash."""
    client.post(
        "/auth/register",
        data={
            "full_name": "Case Legacy User",
            "email": "legacycase@example.com",
            "phone": "+1 555-0144",
            "address": "99 Maple Road",
            "password": "LegacyPassword123",
            "confirm_password": "LegacyPassword123",
        },
    )
    client.post("/auth/logout")

    # Simulate a mixed-case/padded email already present in SQLite users table
    with repos.users._db.connection() as conn:
        conn.execute(
            "UPDATE users SET email = ? WHERE email = ?;",
            (" LegacyCase@Example.COM ", "legacycase@example.com"),
        )

    assert repos.users.get_user_by_email("legacycase@example.com") is not None

    # Duplicate registration must still be rejected cleanly rather than creating a second account
    dup_reg = client.post(
        "/auth/register",
        data={
            "full_name": "Duplicate Attempt",
            "email": "legacycase@example.com",
            "phone": "+1 555-0144",
            "address": "99 Maple Road",
            "password": "LegacyPassword123",
            "confirm_password": "LegacyPassword123",
        },
        follow_redirects=True,
    )
    assert dup_reg.status_code == 200
    assert b"already registered" in dup_reg.data

    # Valid credentials against the mixed-case stored email succeed and respect checkout redirect
    login_ok = client.post(
        "/auth/login?next=/checkout",
        data={"email": "  legacycase@EXAMPLE.com  ", "password": "LegacyPassword123"},
        follow_redirects=False,
    )
    assert login_ok.status_code == 302
    assert login_ok.headers["Location"].endswith("/checkout")
    client.post("/auth/logout")

    # Corrupt/empty password_hash must return standard authentication failure rather than 500
    with repos.users._db.connection() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE LOWER(TRIM(email)) = ?;",
            ("corrupted-no-salt", "legacycase@example.com"),
        )
    malformed = client.post(
        "/auth/login",
        data={"email": "legacycase@example.com", "password": "LegacyPassword123"},
        follow_redirects=True,
    )
    assert malformed.status_code == 200
    assert b"Invalid email or password." in malformed.data
