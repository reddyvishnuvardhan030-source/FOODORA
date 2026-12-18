"""Application configuration loaded from environment variables."""

from __future__ import annotations

import json
import os
import secrets
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

_INSECURE_SECRET_PLACEHOLDERS = {
    "",
    "replace-with-a-cryptographically-random-secret-key",
    "replace-with-payment-hmac-signing-secret",
    "change-me",
    "dev-secret-key",
}
_LOCAL_SECRETS_FILE = BASE_DIR / "instance" / ".local_secrets.json"


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_float(value: str | None, default: float) -> float:
    if value is None or not value.strip():
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _parse_int(value: str | None, default: int) -> int:
    if value is None or not value.strip():
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _resolve_persisted_secret(
    env_var: str,
    *,
    storage_file: Path | None = None,
) -> str:
    """Resolve secret from environment, or persist one per workspace in local development."""
    env_name = os.getenv("FLASK_ENV", "development").strip().lower()
    raw_secret = os.getenv(env_var, "").strip()
    if raw_secret and raw_secret not in _INSECURE_SECRET_PLACEHOLDERS:
        return raw_secret
    if env_name == "production":
        raise RuntimeError(
            f"{env_var} environment variable must be set to a secure random value in production."
        )

    target = storage_file or _LOCAL_SECRETS_FILE
    data: dict[str, str] = {}
    if target.exists():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = {str(k): str(v) for k, v in loaded.items() if isinstance(v, str)}
        except (OSError, ValueError):
            data = {}

    existing = data.get(env_var, "").strip()
    if existing and existing not in _INSECURE_SECRET_PLACEHOLDERS:
        return existing

    generated = secrets.token_hex(32)
    data[env_var] = generated
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass
    return generated


def _resolve_secret_key() -> str:
    return _resolve_persisted_secret("SECRET_KEY")


def _resolve_payment_signing_secret() -> str:
    return _resolve_persisted_secret("PAYMENT_SIGNING_SECRET")


def _resolve_upload_folder() -> str:
    raw = os.getenv("UPLOAD_FOLDER", "").strip()
    if not raw:
        return str((BASE_DIR / "app" / "static" / "uploads").resolve())
    return raw if os.path.isabs(raw) else str((BASE_DIR / raw).resolve())


class Config:
    """Base application configuration."""

    FLASK_ENV: str = os.getenv("FLASK_ENV", "development").strip().lower()
    DEBUG: bool = _parse_bool(os.getenv("FLASK_DEBUG"), FLASK_ENV == "development")
    TESTING: bool = False

    SECRET_KEY: str = _resolve_secret_key()
    SESSION_COOKIE_HTTPONLY: bool = True
    SESSION_COOKIE_SAMESITE: str = "Lax"
    SESSION_COOKIE_SECURE: bool = _parse_bool(os.getenv("SESSION_COOKIE_SECURE"), False)
    PERMANENT_SESSION_LIFETIME: timedelta = timedelta(days=7)
    WTF_CSRF_TIME_LIMIT: int = 3600
    MAX_CONTENT_LENGTH: int = 4 * 1024 * 1024  # 4 MB max request/upload payload

    # File upload destination (configurable for Render mounted disks or local static uploads)
    UPLOAD_FOLDER: str = _resolve_upload_folder()
    DEFAULT_STATIC_UPLOAD_FOLDER: str = str((BASE_DIR / "app" / "static" / "uploads").resolve())
    AUTO_CREATE_TABLES: bool = _parse_bool(os.getenv("AUTO_CREATE_TABLES"), False)

    # Storage configuration ("local" for SQLite, "dynamodb" for AWS DynamoDB)
    STORAGE_BACKEND: str = os.getenv("STORAGE_BACKEND", "local").strip().lower()
    _raw_db_path: str = os.getenv("LOCAL_DB_PATH", "instance/food_delivery.db").strip()
    LOCAL_DB_PATH: str = (
        _raw_db_path
        if os.path.isabs(_raw_db_path)
        else str((BASE_DIR / _raw_db_path).resolve())
    )

    # AWS configuration (DynamoDB & SNS)
    AWS_REGION: str = (
        os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "us-east-1"
    ).strip()
    DYNAMODB_ENDPOINT_URL: str | None = os.getenv("DYNAMODB_ENDPOINT_URL", "").strip() or None
    DYNAMODB_TABLE_PREFIX: str = os.getenv("DYNAMODB_TABLE_PREFIX", "").strip()

    # Optional safe startup initialization (CLI scripts remain supported either way)
    AUTO_SEED_ON_START: bool = _parse_bool(os.getenv("AUTO_SEED_ON_START"), False)

    USERS_TABLE: str = f"{DYNAMODB_TABLE_PREFIX}Users"
    RESTAURANTS_TABLE: str = f"{DYNAMODB_TABLE_PREFIX}Restaurants"
    FOOD_ITEMS_TABLE: str = f"{DYNAMODB_TABLE_PREFIX}FoodItems"
    ORDERS_TABLE: str = f"{DYNAMODB_TABLE_PREFIX}Orders"
    PAYMENTS_TABLE: str = f"{DYNAMODB_TABLE_PREFIX}Payments"
    COUPONS_TABLE: str = f"{DYNAMODB_TABLE_PREFIX}Coupons"
    AUDIT_LOGS_TABLE: str = f"{DYNAMODB_TABLE_PREFIX}AuditLogs"
    SETTINGS_TABLE: str = f"{DYNAMODB_TABLE_PREFIX}PlatformSettings"

    SNS_ENABLED: bool = _parse_bool(os.getenv("SNS_ENABLED"), False)
    SNS_TOPIC_ARN: str = os.getenv("SNS_TOPIC_ARN", "").strip()

    # Payment gateway ("sandbox" test verification; Razorpay SDK optional via test/live keys)
    PAYMENT_GATEWAY_MODE: str = os.getenv("PAYMENT_GATEWAY_MODE", "sandbox").strip().lower()
    PAYMENT_SIGNING_SECRET: str = _resolve_payment_signing_secret()

    RAZORPAY_ENABLED: bool = _parse_bool(os.getenv("RAZORPAY_ENABLED"), False)
    RAZORPAY_MODE: str = os.getenv("RAZORPAY_MODE", "test").strip().lower() or "test"
    RAZORPAY_ALLOW_LIVE: bool = _parse_bool(os.getenv("RAZORPAY_ALLOW_LIVE"), False)
    RAZORPAY_KEY_ID: str = os.getenv("RAZORPAY_KEY_ID", "").strip()
    RAZORPAY_KEY_SECRET: str = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
    RAZORPAY_CURRENCY: str = os.getenv("RAZORPAY_CURRENCY", "INR").strip().upper() or "INR"

    # Reverse-proxy / HTTPS / production logging readiness (EC2 + Nginx + Gunicorn)
    TRUST_PROXY: bool = _parse_bool(os.getenv("TRUST_PROXY"), FLASK_ENV == "production")
    PREFERRED_URL_SCHEME: str = (
        os.getenv("PREFERRED_URL_SCHEME", "https" if FLASK_ENV == "production" else "http")
        .strip()
        .lower()
    )
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO").strip().upper()

    # Rate limiting for sensitive endpoints
    RATE_LIMIT_ENABLED: bool = _parse_bool(os.getenv("RATE_LIMIT_ENABLED"), True)
    AUTH_RATE_LIMIT_MAX: int = max(3, _parse_int(os.getenv("AUTH_RATE_LIMIT_MAX"), 15))
    AUTH_RATE_LIMIT_WINDOW_SECS: int = max(
        10, _parse_int(os.getenv("AUTH_RATE_LIMIT_WINDOW_SECS"), 60)
    )

    # Default order pricing rules (overridable persistently via Admin Settings)
    TAX_RATE: float = max(0.0, _parse_float(os.getenv("TAX_RATE"), 0.05))
    DELIVERY_FEE: float = max(0.0, _parse_float(os.getenv("DELIVERY_FEE"), 2.99))
    FREE_DELIVERY_THRESHOLD: float = max(
        0.0, _parse_float(os.getenv("FREE_DELIVERY_THRESHOLD"), 35.00)
    )
    INR_DELIVERY_FEE: float = max(0.0, _parse_float(os.getenv("INR_DELIVERY_FEE"), 29.00))
    INR_FREE_DELIVERY_THRESHOLD: float = max(
        0.0, _parse_float(os.getenv("INR_FREE_DELIVERY_THRESHOLD"), 299.00)
    )


class TestingConfig(Config):
    """Isolated configuration for automated pytest runs."""

    TESTING: bool = True
    DEBUG: bool = False
    WTF_CSRF_ENABLED: bool = False
    RATE_LIMIT_ENABLED: bool = False
    TRUST_PROXY: bool = False
    STORAGE_BACKEND: str = "local"
    AUTO_CREATE_TABLES: bool = False
    AUTO_SEED_ON_START: bool = False
    SNS_ENABLED: bool = False
    SNS_TOPIC_ARN: str = ""
    RAZORPAY_ENABLED: bool = False
    RAZORPAY_MODE: str = "test"
    RAZORPAY_ALLOW_LIVE: bool = False
    RAZORPAY_KEY_ID: str = ""
    RAZORPAY_KEY_SECRET: str = ""
    SECRET_KEY: str = "test-suite-secret-key-not-for-production"
    PAYMENT_SIGNING_SECRET: str = "test-payment-hmac-secret-not-for-production"
