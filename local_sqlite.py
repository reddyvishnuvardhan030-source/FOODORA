"""SQLite repository implementation for local development and testing."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.repositories.base import (
    AuditLogRepository,
    CouponRepository,
    DuplicateEmailError,
    DuplicateKeyError,
    FoodItemRepository,
    OrderRepository,
    PaymentRepository,
    RepositoryContainer,
    RepositoryError,
    RestaurantRepository,
    SettingsRepository,
    UserRepository,
    utc_now_iso,
)


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name});").fetchall()
    return {str(row["name"]) for row in rows}


def _ensure_columns(
    conn: sqlite3.Connection, table_name: str, column_defs: dict[str, str]
) -> None:
    existing = _table_columns(conn, table_name)
    for col_name, col_ddl in column_defs.items():
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl};")


class _SQLiteClient:
    """Manages SQLite connections, base schema creation, and backward-compatible migrations."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    email TEXT UNIQUE NOT NULL,
                    full_name TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    address TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'customer',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);

                CREATE TABLE IF NOT EXISTS restaurants (
                    restaurant_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    cuisine TEXT NOT NULL,
                    description TEXT NOT NULL,
                    image_url TEXT NOT NULL,
                    address TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    delivery_time_mins INTEGER NOT NULL,
                    rating REAL NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS food_items (
                    item_id TEXT PRIMARY KEY,
                    restaurant_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    description TEXT NOT NULL,
                    price REAL NOT NULL,
                    image_url TEXT NOT NULL,
                    is_veg INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (restaurant_id) REFERENCES restaurants(restaurant_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_food_items_restaurant ON food_items(restaurant_id);
                CREATE INDEX IF NOT EXISTS idx_food_items_category ON food_items(category);

                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    customer_name TEXT NOT NULL,
                    customer_phone TEXT NOT NULL,
                    delivery_address TEXT NOT NULL,
                    restaurant_id TEXT NOT NULL,
                    restaurant_name TEXT NOT NULL,
                    items_json TEXT NOT NULL,
                    subtotal REAL NOT NULL,
                    delivery_fee REAL NOT NULL,
                    tax REAL NOT NULL,
                    total_amount REAL NOT NULL,
                    payment_method TEXT NOT NULL,
                    notes TEXT NOT NULL,
                    status TEXT NOT NULL,
                    status_history_json TEXT NOT NULL,
                    notification_log_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_orders_user_created ON orders(user_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_orders_status_created ON orders(status, created_at DESC);

                CREATE TABLE IF NOT EXISTS payments (
                    payment_id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    customer_name TEXT NOT NULL,
                    customer_email TEXT NOT NULL,
                    amount REAL NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    payment_method TEXT NOT NULL,
                    gateway_provider TEXT NOT NULL,
                    gateway_mode TEXT NOT NULL DEFAULT 'sandbox',
                    gateway_order_id TEXT NOT NULL DEFAULT '',
                    gateway_tx_ref TEXT NOT NULL,
                    gateway_nonce TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    refund_status TEXT NOT NULL DEFAULT 'None',
                    refund_reason TEXT NOT NULL DEFAULT '',
                    refund_amount REAL NOT NULL DEFAULT 0.0,
                    refund_reference TEXT NOT NULL DEFAULT '',
                    receipt_number TEXT NOT NULL DEFAULT '',
                    failure_reason TEXT NOT NULL DEFAULT '',
                    verified_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_payments_order ON payments(order_id);
                CREATE INDEX IF NOT EXISTS idx_payments_user_created ON payments(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS coupons (
                    code TEXT PRIMARY KEY,
                    description TEXT NOT NULL DEFAULT '',
                    discount_type TEXT NOT NULL,
                    discount_value REAL NOT NULL,
                    min_order_amount REAL NOT NULL DEFAULT 0.0,
                    max_discount REAL NOT NULL DEFAULT 0.0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    expires_at TEXT NOT NULL DEFAULT '',
                    usage_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    log_id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL,
                    actor_name TEXT NOT NULL,
                    actor_role TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    ip_address TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC);

                CREATE TABLE IF NOT EXISTS platform_settings (
                    setting_key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

            # Backward-compatible schema migrations for existing SQLite databases
            _ensure_columns(
                conn,
                "users",
                {
                    "profile_photo_url": "TEXT NOT NULL DEFAULT ''",
                    "saved_addresses_json": "TEXT NOT NULL DEFAULT '[]'",
                    "favorite_restaurants_json": "TEXT NOT NULL DEFAULT '[]'",
                    "favorite_items_json": "TEXT NOT NULL DEFAULT '[]'",
                    "is_active": "INTEGER NOT NULL DEFAULT 1",
                    "employee_id": "TEXT NOT NULL DEFAULT ''",
                    "employee_role": "TEXT NOT NULL DEFAULT ''",
                    "responsibilities": "TEXT NOT NULL DEFAULT ''",
                    "assigned_restaurant_id": "TEXT NOT NULL DEFAULT ''",
                },
            )
            _ensure_columns(
                conn,
                "restaurants",
                {
                    "logo_url": "TEXT NOT NULL DEFAULT ''",
                    "currency": "TEXT NOT NULL DEFAULT 'USD'",
                },
            )
            _ensure_columns(
                conn,
                "food_items",
                {
                    "discounted_price": "REAL",
                    "prep_time_mins": "INTEGER NOT NULL DEFAULT 20",
                    "is_featured": "INTEGER NOT NULL DEFAULT 0",
                    "currency": "TEXT NOT NULL DEFAULT 'USD'",
                    "reviews_json": "TEXT NOT NULL DEFAULT '[]'",
                    "review_count": "INTEGER NOT NULL DEFAULT 0",
                    "rating": "REAL",
                },
            )
            _ensure_columns(
                conn,
                "orders",
                {
                    "currency": "TEXT NOT NULL DEFAULT 'USD'",
                    "discount_amount": "REAL NOT NULL DEFAULT 0.0",
                    "coupon_code": "TEXT NOT NULL DEFAULT ''",
                    "payment_status": "TEXT NOT NULL DEFAULT 'Pending'",
                    "transaction_id": "TEXT NOT NULL DEFAULT ''",
                    "receipt_number": "TEXT NOT NULL DEFAULT ''",
                    "assigned_employee_id": "TEXT NOT NULL DEFAULT ''",
                    "assigned_employee_name": "TEXT NOT NULL DEFAULT ''",
                    "delivery_partner_json": "TEXT NOT NULL DEFAULT '{}'",
                    "tracking_data_json": "TEXT NOT NULL DEFAULT '{}'",
                },
            )
            _ensure_columns(
                conn,
                "payments",
                {
                    "gateway_mode": "TEXT NOT NULL DEFAULT 'sandbox'",
                    "gateway_order_id": "TEXT NOT NULL DEFAULT ''",
                    "refund_reference": "TEXT NOT NULL DEFAULT ''",
                },
            )

    def health_check(self) -> dict[str, Any]:
        try:
            with self.connection() as conn:
                row = conn.execute("SELECT 1 AS ok;").fetchone()
            return {
                "backend": "local_sqlite",
                "status": "ok" if row and row["ok"] == 1 else "error",
                "database_path": self.db_path,
            }
        except sqlite3.Error as exc:
            return {
                "backend": "local_sqlite",
                "status": "error",
                "error": str(exc),
            }


def _apply_allowed_updates(
    table: str,
    pk_column: str,
    pk_value: str,
    updates: dict[str, Any],
    allowed_fields: set[str],
    bool_fields: set[str] | None = None,
    float_fields: set[str] | None = None,
    json_field_map: dict[str, str] | None = None,
) -> tuple[str, list[Any]] | None:
    bool_fields = bool_fields or set()
    float_fields = float_fields or set()
    json_field_map = json_field_map or {}
    fields_to_set: list[str] = []
    values: list[Any] = []

    for key, val in updates.items():
        if key not in allowed_fields:
            continue
        if key in json_field_map:
            col = json_field_map[key]
            fields_to_set.append(f"{col} = ?")
            values.append(json.dumps(val))
            continue
        fields_to_set.append(f"{key} = ?")
        if key in bool_fields:
            values.append(1 if val else 0)
        elif key in float_fields:
            values.append(round(float(val), 2) if val is not None else None)
        else:
            values.append(val)

    if not fields_to_set:
        return None

    fields_to_set.append("updated_at = ?")
    values.append(updates.get("updated_at") or utc_now_iso())
    values.append(pk_value)
    sql = f"UPDATE {table} SET {', '.join(fields_to_set)} WHERE {pk_column} = ?;"
    return sql, values


class SQLiteUserRepository(UserRepository):
    """SQLite implementation of UserRepository."""

    _UPDATABLE_FIELDS = {
        "full_name",
        "phone",
        "address",
        "password_hash",
        "role",
        "profile_photo_url",
        "saved_addresses",
        "favorite_restaurants",
        "favorite_items",
        "is_active",
        "employee_id",
        "employee_role",
        "responsibilities",
        "assigned_restaurant_id",
    }

    _JSON_MAP = {
        "saved_addresses": "saved_addresses_json",
        "favorite_restaurants": "favorite_restaurants_json",
        "favorite_items": "favorite_items_json",
    }

    def __init__(self, db: _SQLiteClient) -> None:
        self._db = db

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        raw = dict(row)
        return {
            "user_id": raw["user_id"],
            "email": raw["email"],
            "full_name": raw["full_name"],
            "phone": raw.get("phone", ""),
            "address": raw.get("address", ""),
            "password_hash": raw["password_hash"],
            "role": raw.get("role", "customer"),
            "profile_photo_url": raw.get("profile_photo_url", ""),
            "saved_addresses": json.loads(raw.get("saved_addresses_json") or "[]"),
            "favorite_restaurants": json.loads(raw.get("favorite_restaurants_json") or "[]"),
            "favorite_items": json.loads(raw.get("favorite_items_json") or "[]"),
            "is_active": bool(raw.get("is_active", 1)),
            "employee_id": raw.get("employee_id", ""),
            "employee_role": raw.get("employee_role", ""),
            "responsibilities": raw.get("responsibilities", ""),
            "assigned_restaurant_id": raw.get("assigned_restaurant_id", ""),
            "created_at": raw["created_at"],
            "updated_at": raw["updated_at"],
        }

    def create_user(self, user_data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        saved_addresses = list(user_data.get("saved_addresses") or [])
        default_address = str(user_data.get("address", "")).strip()
        if default_address and not saved_addresses:
            saved_addresses = [
                {
                    "address_id": str(uuid.uuid4()),
                    "label": "Default",
                    "address": default_address,
                    "is_default": True,
                }
            ]

        normalized_email = str(user_data["email"]).strip().lower()
        if self.get_user_by_email(normalized_email) is not None:
            raise DuplicateEmailError("An account with this email already exists.")

        employee_id = str(user_data.get("employee_id", "")).strip().upper()
        if employee_id and self.get_user_by_employee_id(employee_id) is not None:
            raise DuplicateKeyError(f"Employee ID '{employee_id}' is already assigned.")

        record = {
            "user_id": user_data.get("user_id") or str(uuid.uuid4()),
            "email": normalized_email,
            "full_name": str(user_data["full_name"]).strip(),
            "phone": str(user_data.get("phone", "")).strip(),
            "address": default_address,
            "password_hash": str(user_data["password_hash"]),
            "role": str(user_data.get("role", "customer")),
            "profile_photo_url": str(user_data.get("profile_photo_url", "")).strip(),
            "saved_addresses": saved_addresses,
            "favorite_restaurants": list(user_data.get("favorite_restaurants") or []),
            "favorite_items": list(user_data.get("favorite_items") or []),
            "is_active": bool(user_data.get("is_active", True)),
            "employee_id": employee_id,
            "employee_role": str(user_data.get("employee_role", "")).strip(),
            "responsibilities": str(user_data.get("responsibilities", "")).strip(),
            "assigned_restaurant_id": str(user_data.get("assigned_restaurant_id", "")).strip(),
            "created_at": user_data.get("created_at") or now,
            "updated_at": user_data.get("updated_at") or now,
        }
        try:
            with self._db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO users (
                        user_id, email, full_name, phone, address, password_hash, role,
                        profile_photo_url, saved_addresses_json, favorite_restaurants_json,
                        favorite_items_json, is_active, employee_id, employee_role,
                        responsibilities, assigned_restaurant_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        record["user_id"],
                        record["email"],
                        record["full_name"],
                        record["phone"],
                        record["address"],
                        record["password_hash"],
                        record["role"],
                        record["profile_photo_url"],
                        json.dumps(record["saved_addresses"]),
                        json.dumps(record["favorite_restaurants"]),
                        json.dumps(record["favorite_items"]),
                        1 if record["is_active"] else 0,
                        record["employee_id"],
                        record["employee_role"],
                        record["responsibilities"],
                        record["assigned_restaurant_id"],
                        record["created_at"],
                        record["updated_at"],
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateEmailError("An account with this email already exists.") from exc
        except sqlite3.Error as exc:
            raise RepositoryError(f"Failed to create user: {exc}") from exc
        return record

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        with self._db.connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?;", (user_id,)).fetchone()
        return self._row_to_dict(row)

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        normalized = (email or "").strip().lower()
        if not normalized:
            return None
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE email = ? OR LOWER(TRIM(email)) = ?;",
                (normalized, normalized),
            ).fetchone()
        return self._row_to_dict(row)

    def get_user_by_employee_id(self, employee_id: str) -> dict[str, Any] | None:
        normalized = employee_id.strip().upper()
        if not normalized:
            return None
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE UPPER(employee_id) = ?;", (normalized,)
            ).fetchone()
        return self._row_to_dict(row)

    def update_user(self, user_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        if "employee_id" in updates and str(updates["employee_id"]).strip():
            emp_id = str(updates["employee_id"]).strip().upper()
            existing = self.get_user_by_employee_id(emp_id)
            if existing is not None and existing["user_id"] != user_id:
                raise DuplicateKeyError(f"Employee ID '{emp_id}' is already assigned.")
            updates = dict(updates)
            updates["employee_id"] = emp_id

        built = _apply_allowed_updates(
            "users",
            "user_id",
            user_id,
            updates,
            self._UPDATABLE_FIELDS,
            bool_fields={"is_active"},
            json_field_map=self._JSON_MAP,
        )
        if built is None:
            return self.get_user_by_id(user_id)
        sql, values = built
        with self._db.connection() as conn:
            conn.execute(sql, values)
        return self.get_user_by_id(user_id)

    def list_users(self, role: str | None = None) -> list[dict[str, Any]]:
        with self._db.connection() as conn:
            if role and role.strip():
                rows = conn.execute(
                    "SELECT * FROM users WHERE role = ? ORDER BY created_at DESC;",
                    (role.strip(),),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM users ORDER BY created_at DESC;").fetchall()
        return [self._row_to_dict(r) for r in rows if r is not None]  # type: ignore[misc]


class SQLiteRestaurantRepository(RestaurantRepository):
    """SQLite implementation of RestaurantRepository."""

    _UPDATABLE_FIELDS = {
        "name",
        "cuisine",
        "description",
        "image_url",
        "logo_url",
        "address",
        "phone",
        "delivery_time_mins",
        "rating",
        "currency",
        "is_active",
    }

    def __init__(self, db: _SQLiteClient) -> None:
        self._db = db

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["is_active"] = bool(item["is_active"])
        item["delivery_time_mins"] = int(item["delivery_time_mins"])
        item["rating"] = round(float(item["rating"]), 1)
        item["currency"] = str(item.get("currency") or "USD").strip().upper() or "USD"
        item.setdefault("logo_url", "")
        return item

    def create_restaurant(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        record = {
            "restaurant_id": data.get("restaurant_id") or str(uuid.uuid4()),
            "name": str(data["name"]).strip(),
            "cuisine": str(data["cuisine"]).strip(),
            "description": str(data.get("description", "")).strip(),
            "image_url": str(data.get("image_url", "")).strip(),
            "logo_url": str(data.get("logo_url", "")).strip(),
            "address": str(data.get("address", "")).strip(),
            "phone": str(data.get("phone", "")).strip(),
            "delivery_time_mins": int(data.get("delivery_time_mins", 30)),
            "rating": round(float(data.get("rating", 4.5)), 1),
            "currency": str(data.get("currency") or "USD").strip().upper() or "USD",
            "is_active": bool(data.get("is_active", True)),
            "created_at": data.get("created_at") or now,
            "updated_at": data.get("updated_at") or now,
        }
        with self._db.connection() as conn:
            conn.execute(
                """
                INSERT INTO restaurants (
                    restaurant_id, name, cuisine, description, image_url, logo_url,
                    address, phone, delivery_time_mins, rating, currency, is_active,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    record["restaurant_id"],
                    record["name"],
                    record["cuisine"],
                    record["description"],
                    record["image_url"],
                    record["logo_url"],
                    record["address"],
                    record["phone"],
                    record["delivery_time_mins"],
                    record["rating"],
                    record["currency"],
                    1 if record["is_active"] else 0,
                    record["created_at"],
                    record["updated_at"],
                ),
            )
        return record

    def get_restaurant_by_id(self, restaurant_id: str) -> dict[str, Any] | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM restaurants WHERE restaurant_id = ?;", (restaurant_id,)
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def list_restaurants(
        self, active_only: bool = False, search: str = "", cuisine: str = ""
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if active_only:
            clauses.append("is_active = 1")
        if cuisine.strip():
            clauses.append("LOWER(cuisine) = ?")
            params.append(cuisine.strip().lower())
        if search.strip():
            term = f"%{search.strip().lower()}%"
            clauses.append("(LOWER(name) LIKE ? OR LOWER(cuisine) LIKE ? OR LOWER(description) LIKE ?)")
            params.extend([term, term, term])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM restaurants {where_sql} ORDER BY rating DESC, name ASC;"
        with self._db.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_restaurant(self, restaurant_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        built = _apply_allowed_updates(
            "restaurants",
            "restaurant_id",
            restaurant_id,
            updates,
            self._UPDATABLE_FIELDS,
            bool_fields={"is_active"},
            float_fields={"rating"},
        )
        if built is None:
            return self.get_restaurant_by_id(restaurant_id)
        sql, values = built
        with self._db.connection() as conn:
            conn.execute(sql, values)
        return self.get_restaurant_by_id(restaurant_id)

    def delete_restaurant(self, restaurant_id: str) -> bool:
        with self._db.connection() as conn:
            cursor = conn.execute(
                "DELETE FROM restaurants WHERE restaurant_id = ?;", (restaurant_id,)
            )
        return cursor.rowcount > 0


class SQLiteFoodItemRepository(FoodItemRepository):
    """SQLite implementation of FoodItemRepository."""

    _UPDATABLE_FIELDS = {
        "restaurant_id",
        "name",
        "category",
        "description",
        "price",
        "discounted_price",
        "image_url",
        "is_veg",
        "is_available",
        "prep_time_mins",
        "is_featured",
        "currency",
        "reviews",
        "review_count",
        "rating",
    }
    _JSON_MAP = {
        "reviews": "reviews_json",
    }

    def __init__(self, db: _SQLiteClient) -> None:
        self._db = db

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        price = round(float(item["price"]), 2)
        raw_disc = item.get("discounted_price")
        disc = round(float(raw_disc), 2) if raw_disc is not None else None
        if disc is not None and (disc <= 0 or disc >= price):
            disc = None
        reviews = json.loads(item.pop("reviews_json", "[]") or "[]")
        review_count = int(item.get("review_count") or len(reviews))
        raw_rating = item.get("rating")
        rating = round(float(raw_rating), 1) if raw_rating is not None and review_count > 0 else None
        item["price"] = price
        item["discounted_price"] = disc
        item["effective_price"] = disc if disc is not None else price
        item["prep_time_mins"] = int(item.get("prep_time_mins") or 20)
        item["is_veg"] = bool(item["is_veg"])
        item["is_available"] = bool(item["is_available"])
        item["is_featured"] = bool(item.get("is_featured", 0))
        item["currency"] = str(item.get("currency") or "USD").strip().upper() or "USD"
        item["reviews"] = reviews
        item["review_count"] = review_count
        item["rating"] = rating
        return item

    def create_food_item(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        price = round(float(data["price"]), 2)
        raw_disc = data.get("discounted_price")
        disc = round(float(raw_disc), 2) if raw_disc is not None else None
        if disc is not None and (disc <= 0 or disc >= price):
            disc = None
        reviews = list(data.get("reviews") or [])
        review_count = int(data.get("review_count") or len(reviews))
        raw_rating = data.get("rating")
        rating = round(float(raw_rating), 1) if raw_rating is not None and review_count > 0 else None

        record = {
            "item_id": data.get("item_id") or str(uuid.uuid4()),
            "restaurant_id": str(data["restaurant_id"]),
            "name": str(data["name"]).strip(),
            "category": str(data["category"]).strip(),
            "description": str(data.get("description", "")).strip(),
            "price": price,
            "discounted_price": disc,
            "effective_price": disc if disc is not None else price,
            "image_url": str(data.get("image_url", "")).strip(),
            "is_veg": bool(data.get("is_veg", False)),
            "is_available": bool(data.get("is_available", True)),
            "prep_time_mins": int(data.get("prep_time_mins", 20)),
            "is_featured": bool(data.get("is_featured", False)),
            "currency": str(data.get("currency") or "USD").strip().upper() or "USD",
            "reviews": reviews,
            "review_count": review_count,
            "rating": rating,
            "created_at": data.get("created_at") or now,
            "updated_at": data.get("updated_at") or now,
        }
        try:
            with self._db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO food_items (
                        item_id, restaurant_id, name, category, description,
                        price, discounted_price, image_url, is_veg, is_available,
                        prep_time_mins, is_featured, currency, reviews_json,
                        review_count, rating, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        record["item_id"],
                        record["restaurant_id"],
                        record["name"],
                        record["category"],
                        record["description"],
                        record["price"],
                        record["discounted_price"],
                        record["image_url"],
                        1 if record["is_veg"] else 0,
                        1 if record["is_available"] else 0,
                        record["prep_time_mins"],
                        1 if record["is_featured"] else 0,
                        record["currency"],
                        json.dumps(record["reviews"]),
                        record["review_count"],
                        record["rating"],
                        record["created_at"],
                        record["updated_at"],
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise RepositoryError(f"Invalid restaurant reference for food item: {exc}") from exc
        return record

    def get_food_item_by_id(self, item_id: str) -> dict[str, Any] | None:
        with self._db.connection() as conn:
            row = conn.execute("SELECT * FROM food_items WHERE item_id = ?;", (item_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def list_food_items(
        self,
        restaurant_id: str | None = None,
        category: str | None = None,
        available_only: bool = False,
        search: str = "",
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if restaurant_id:
            clauses.append("restaurant_id = ?")
            params.append(restaurant_id)
        if category and category.strip():
            clauses.append("LOWER(category) = ?")
            params.append(category.strip().lower())
        if available_only:
            clauses.append("is_available = 1")
        if search.strip():
            term = f"%{search.strip().lower()}%"
            clauses.append("(LOWER(name) LIKE ? OR LOWER(description) LIKE ? OR LOWER(category) LIKE ?)")
            params.extend([term, term, term])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM food_items {where_sql} ORDER BY is_featured DESC, category ASC, name ASC;"
        with self._db.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_food_item(self, item_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        built = _apply_allowed_updates(
            "food_items",
            "item_id",
            item_id,
            updates,
            self._UPDATABLE_FIELDS,
            bool_fields={"is_veg", "is_available", "is_featured"},
            float_fields={"price", "discounted_price", "rating"},
            json_field_map=self._JSON_MAP,
        )
        if built is None:
            return self.get_food_item_by_id(item_id)
        sql, values = built
        with self._db.connection() as conn:
            conn.execute(sql, values)
        return self.get_food_item_by_id(item_id)

    def delete_food_item(self, item_id: str) -> bool:
        with self._db.connection() as conn:
            cursor = conn.execute("DELETE FROM food_items WHERE item_id = ?;", (item_id,))
        return cursor.rowcount > 0

    def delete_food_items_by_restaurant(self, restaurant_id: str) -> int:
        with self._db.connection() as conn:
            cursor = conn.execute(
                "DELETE FROM food_items WHERE restaurant_id = ?;", (restaurant_id,)
            )
        return cursor.rowcount


class SQLiteOrderRepository(OrderRepository):
    """SQLite implementation of OrderRepository."""

    _UPDATABLE_FIELDS = {
        "status",
        "payment_method",
        "payment_status",
        "transaction_id",
        "receipt_number",
        "assigned_employee_id",
        "assigned_employee_name",
        "delivery_partner",
        "tracking_data",
        "notes",
        "currency",
        "status_history",
        "notification_log",
    }
    _JSON_MAP = {
        "delivery_partner": "delivery_partner_json",
        "tracking_data": "tracking_data_json",
        "status_history": "status_history_json",
        "notification_log": "notification_log_json",
    }

    def __init__(self, db: _SQLiteClient) -> None:
        self._db = db

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        raw = dict(row)
        return {
            "order_id": raw["order_id"],
            "user_id": raw["user_id"],
            "customer_name": raw["customer_name"],
            "customer_phone": raw["customer_phone"],
            "delivery_address": raw["delivery_address"],
            "restaurant_id": raw["restaurant_id"],
            "restaurant_name": raw["restaurant_name"],
            "items": json.loads(raw["items_json"]),
            "subtotal": round(float(raw["subtotal"]), 2),
            "discount_amount": round(float(raw.get("discount_amount", 0.0)), 2),
            "coupon_code": raw.get("coupon_code", ""),
            "delivery_fee": round(float(raw["delivery_fee"]), 2),
            "tax": round(float(raw["tax"]), 2),
            "total_amount": round(float(raw["total_amount"]), 2),
            "currency": str(raw.get("currency") or "USD").strip().upper() or "USD",
            "payment_method": raw["payment_method"],
            "payment_status": raw.get("payment_status", "Pending"),
            "transaction_id": raw.get("transaction_id", ""),
            "receipt_number": raw.get("receipt_number", ""),
            "assigned_employee_id": raw.get("assigned_employee_id", ""),
            "assigned_employee_name": raw.get("assigned_employee_name", ""),
            "delivery_partner": json.loads(raw.get("delivery_partner_json") or "{}"),
            "tracking_data": json.loads(raw.get("tracking_data_json") or "{}"),
            "notes": raw["notes"],
            "status": raw["status"],
            "status_history": json.loads(raw["status_history_json"]),
            "notification_log": json.loads(raw["notification_log_json"]),
            "created_at": raw["created_at"],
            "updated_at": raw["updated_at"],
        }

    def create_order(self, order_data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        record = {
            "order_id": order_data.get("order_id") or str(uuid.uuid4()),
            "user_id": str(order_data["user_id"]),
            "customer_name": str(order_data["customer_name"]).strip(),
            "customer_phone": str(order_data["customer_phone"]).strip(),
            "delivery_address": str(order_data["delivery_address"]).strip(),
            "restaurant_id": str(order_data["restaurant_id"]),
            "restaurant_name": str(order_data["restaurant_name"]).strip(),
            "items": list(order_data["items"]),
            "subtotal": round(float(order_data["subtotal"]), 2),
            "discount_amount": round(float(order_data.get("discount_amount", 0.0)), 2),
            "coupon_code": str(order_data.get("coupon_code", "")).strip(),
            "delivery_fee": round(float(order_data["delivery_fee"]), 2),
            "tax": round(float(order_data["tax"]), 2),
            "total_amount": round(float(order_data["total_amount"]), 2),
            "currency": str(order_data.get("currency") or "USD").strip().upper() or "USD",
            "payment_method": str(order_data.get("payment_method", "Cash on Delivery")),
            "payment_status": str(order_data.get("payment_status", "Pending")),
            "transaction_id": str(order_data.get("transaction_id", "")),
            "receipt_number": str(order_data.get("receipt_number", "")),
            "assigned_employee_id": str(order_data.get("assigned_employee_id", "")),
            "assigned_employee_name": str(order_data.get("assigned_employee_name", "")),
            "delivery_partner": dict(order_data.get("delivery_partner") or {}),
            "tracking_data": dict(order_data.get("tracking_data") or {}),
            "notes": str(order_data.get("notes", "")).strip(),
            "status": str(order_data.get("status", "Placed")),
            "status_history": list(order_data.get("status_history", [])),
            "notification_log": list(order_data.get("notification_log", [])),
            "created_at": order_data.get("created_at") or now,
            "updated_at": order_data.get("updated_at") or now,
        }
        with self._db.connection() as conn:
            conn.execute(
                """
                INSERT INTO orders (
                    order_id, user_id, customer_name, customer_phone, delivery_address,
                    restaurant_id, restaurant_name, items_json, subtotal, discount_amount,
                    coupon_code, delivery_fee, tax, total_amount, currency, payment_method,
                    payment_status, transaction_id, receipt_number, assigned_employee_id,
                    assigned_employee_name, delivery_partner_json, tracking_data_json,
                    notes, status, status_history_json, notification_log_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    record["order_id"],
                    record["user_id"],
                    record["customer_name"],
                    record["customer_phone"],
                    record["delivery_address"],
                    record["restaurant_id"],
                    record["restaurant_name"],
                    json.dumps(record["items"]),
                    record["subtotal"],
                    record["discount_amount"],
                    record["coupon_code"],
                    record["delivery_fee"],
                    record["tax"],
                    record["total_amount"],
                    record["currency"],
                    record["payment_method"],
                    record["payment_status"],
                    record["transaction_id"],
                    record["receipt_number"],
                    record["assigned_employee_id"],
                    record["assigned_employee_name"],
                    json.dumps(record["delivery_partner"]),
                    json.dumps(record["tracking_data"]),
                    record["notes"],
                    record["status"],
                    json.dumps(record["status_history"]),
                    json.dumps(record["notification_log"]),
                    record["created_at"],
                    record["updated_at"],
                ),
            )
        return record

    def get_order_by_id(self, order_id: str) -> dict[str, Any] | None:
        with self._db.connection() as conn:
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?;", (order_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def list_orders_by_user(self, user_id: str) -> list[dict[str, Any]]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC;",
                (user_id,),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def list_all_orders(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._db.connection() as conn:
            if status and status.strip():
                rows = conn.execute(
                    "SELECT * FROM orders WHERE status = ? ORDER BY created_at DESC;",
                    (status.strip(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM orders ORDER BY created_at DESC;"
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_order_status(
        self,
        order_id: str,
        new_status: str,
        status_history: list[dict[str, Any]],
        notification_log: list[dict[str, Any]] | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any] | None:
        updates: dict[str, Any] = {
            "status": new_status,
            "status_history": status_history,
            "updated_at": updated_at or utc_now_iso(),
        }
        if notification_log is not None:
            updates["notification_log"] = notification_log
        return self.update_order_fields(order_id, updates)

    def update_order_fields(self, order_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        built = _apply_allowed_updates(
            "orders",
            "order_id",
            order_id,
            updates,
            self._UPDATABLE_FIELDS,
            json_field_map=self._JSON_MAP,
        )
        if built is None:
            return self.get_order_by_id(order_id)
        sql, values = built
        with self._db.connection() as conn:
            conn.execute(sql, values)
        return self.get_order_by_id(order_id)


class SQLitePaymentRepository(PaymentRepository):
    """SQLite implementation of PaymentRepository."""

    _UPDATABLE_FIELDS = {
        "gateway_mode",
        "gateway_order_id",
        "gateway_tx_ref",
        "status",
        "refund_status",
        "refund_reason",
        "refund_amount",
        "refund_reference",
        "receipt_number",
        "failure_reason",
        "verified_at",
    }

    def __init__(self, db: _SQLiteClient) -> None:
        self._db = db

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["amount"] = round(float(item["amount"]), 2)
        item["refund_amount"] = round(float(item.get("refund_amount", 0.0)), 2)
        return item

    def create_payment(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        record = {
            "payment_id": data.get("payment_id") or str(uuid.uuid4()),
            "order_id": str(data["order_id"]),
            "user_id": str(data["user_id"]),
            "customer_name": str(data.get("customer_name", "")).strip(),
            "customer_email": str(data.get("customer_email", "")).strip(),
            "amount": round(float(data["amount"]), 2),
            "currency": str(data.get("currency", "USD")),
            "payment_method": str(data["payment_method"]),
            "gateway_provider": str(data.get("gateway_provider", "sandbox")),
            "gateway_mode": str(data.get("gateway_mode", "sandbox")),
            "gateway_order_id": str(data.get("gateway_order_id", "")),
            "gateway_tx_ref": str(data.get("gateway_tx_ref", "")),
            "gateway_nonce": str(data.get("gateway_nonce", "")),
            "status": str(data.get("status", "Initiated")),
            "refund_status": str(data.get("refund_status", "None")),
            "refund_reason": str(data.get("refund_reason", "")),
            "refund_amount": round(float(data.get("refund_amount", 0.0)), 2),
            "refund_reference": str(data.get("refund_reference", "")),
            "receipt_number": str(data.get("receipt_number", "")),
            "failure_reason": str(data.get("failure_reason", "")),
            "verified_at": str(data.get("verified_at", "")),
            "created_at": data.get("created_at") or now,
            "updated_at": data.get("updated_at") or now,
        }
        with self._db.connection() as conn:
            conn.execute(
                """
                INSERT INTO payments (
                    payment_id, order_id, user_id, customer_name, customer_email,
                    amount, currency, payment_method, gateway_provider, gateway_mode,
                    gateway_order_id, gateway_tx_ref, gateway_nonce, status,
                    refund_status, refund_reason, refund_amount, refund_reference,
                    receipt_number, failure_reason, verified_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    record["payment_id"],
                    record["order_id"],
                    record["user_id"],
                    record["customer_name"],
                    record["customer_email"],
                    record["amount"],
                    record["currency"],
                    record["payment_method"],
                    record["gateway_provider"],
                    record["gateway_mode"],
                    record["gateway_order_id"],
                    record["gateway_tx_ref"],
                    record["gateway_nonce"],
                    record["status"],
                    record["refund_status"],
                    record["refund_reason"],
                    record["refund_amount"],
                    record["refund_reference"],
                    record["receipt_number"],
                    record["failure_reason"],
                    record["verified_at"],
                    record["created_at"],
                    record["updated_at"],
                ),
            )
        return record

    def get_payment_by_id(self, payment_id: str) -> dict[str, Any] | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM payments WHERE payment_id = ?;", (payment_id,)
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def get_payment_by_order_id(self, order_id: str) -> dict[str, Any] | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM payments WHERE order_id = ? ORDER BY created_at DESC LIMIT 1;",
                (order_id,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def list_payments_by_user(self, user_id: str) -> list[dict[str, Any]]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM payments WHERE user_id = ? ORDER BY created_at DESC;",
                (user_id,),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def list_all_payments(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._db.connection() as conn:
            if status and status.strip():
                rows = conn.execute(
                    "SELECT * FROM payments WHERE status = ? ORDER BY created_at DESC;",
                    (status.strip(),),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM payments ORDER BY created_at DESC;").fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_payment(self, payment_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        built = _apply_allowed_updates(
            "payments",
            "payment_id",
            payment_id,
            updates,
            self._UPDATABLE_FIELDS,
            float_fields={"refund_amount"},
        )
        if built is None:
            return self.get_payment_by_id(payment_id)
        sql, values = built
        with self._db.connection() as conn:
            conn.execute(sql, values)
        return self.get_payment_by_id(payment_id)


class SQLiteCouponRepository(CouponRepository):
    """SQLite implementation of CouponRepository."""

    _UPDATABLE_FIELDS = {
        "description",
        "discount_type",
        "discount_value",
        "min_order_amount",
        "max_discount",
        "is_active",
        "expires_at",
        "usage_count",
    }

    def __init__(self, db: _SQLiteClient) -> None:
        self._db = db

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["discount_value"] = round(float(item["discount_value"]), 2)
        item["min_order_amount"] = round(float(item["min_order_amount"]), 2)
        item["max_discount"] = round(float(item["max_discount"]), 2)
        item["is_active"] = bool(item["is_active"])
        item["usage_count"] = int(item.get("usage_count", 0))
        return item

    def create_coupon(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        record = {
            "code": str(data["code"]).strip().upper(),
            "description": str(data.get("description", "")).strip(),
            "discount_type": str(data.get("discount_type", "percent")),
            "discount_value": round(float(data["discount_value"]), 2),
            "min_order_amount": round(float(data.get("min_order_amount", 0.0)), 2),
            "max_discount": round(float(data.get("max_discount", 0.0)), 2),
            "is_active": bool(data.get("is_active", True)),
            "expires_at": str(data.get("expires_at", "")).strip(),
            "usage_count": int(data.get("usage_count", 0)),
            "created_at": data.get("created_at") or now,
            "updated_at": data.get("updated_at") or now,
        }
        try:
            with self._db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO coupons (
                        code, description, discount_type, discount_value, min_order_amount,
                        max_discount, is_active, expires_at, usage_count, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        record["code"],
                        record["description"],
                        record["discount_type"],
                        record["discount_value"],
                        record["min_order_amount"],
                        record["max_discount"],
                        1 if record["is_active"] else 0,
                        record["expires_at"],
                        record["usage_count"],
                        record["created_at"],
                        record["updated_at"],
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateKeyError(f"Coupon '{record['code']}' already exists.") from exc
        return record

    def get_coupon_by_code(self, code: str | None) -> dict[str, Any] | None:
        normalized = (code or "").strip().upper()
        if not normalized:
            return None
        with self._db.connection() as conn:
            row = conn.execute("SELECT * FROM coupons WHERE code = ?;", (normalized,)).fetchone()
        return self._row_to_dict(row) if row else None

    def list_coupons(self, active_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM coupons"
        if active_only:
            sql += " WHERE is_active = 1"
        sql += " ORDER BY created_at DESC;"
        with self._db.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_coupon(self, code: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        normalized = (code or "").strip().upper()
        if not normalized:
            return None
        built = _apply_allowed_updates(
            "coupons",
            "code",
            normalized,
            updates,
            self._UPDATABLE_FIELDS,
            bool_fields={"is_active"},
            float_fields={"discount_value", "min_order_amount", "max_discount"},
        )
        if built is None:
            return self.get_coupon_by_code(normalized)
        sql, values = built
        with self._db.connection() as conn:
            conn.execute(sql, values)
        return self.get_coupon_by_code(normalized)

    def delete_coupon(self, code: str | None) -> bool:
        normalized = (code or "").strip().upper()
        if not normalized:
            return False
        with self._db.connection() as conn:
            cursor = conn.execute("DELETE FROM coupons WHERE code = ?;", (normalized,))
        return cursor.rowcount > 0


class SQLiteAuditLogRepository(AuditLogRepository):
    """SQLite implementation of AuditLogRepository."""

    def __init__(self, db: _SQLiteClient) -> None:
        self._db = db

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        raw = dict(row)
        return {
            "log_id": raw["log_id"],
            "actor_id": raw["actor_id"],
            "actor_name": raw["actor_name"],
            "actor_role": raw["actor_role"],
            "action": raw["action"],
            "target_type": raw["target_type"],
            "target_id": raw["target_id"],
            "details": json.loads(raw.get("details_json") or "{}"),
            "ip_address": raw.get("ip_address", ""),
            "created_at": raw["created_at"],
        }

    def create_audit_log(self, data: dict[str, Any]) -> dict[str, Any]:
        record = {
            "log_id": data.get("log_id") or str(uuid.uuid4()),
            "actor_id": str(data.get("actor_id", "")),
            "actor_name": str(data.get("actor_name", "")),
            "actor_role": str(data.get("actor_role", "")),
            "action": str(data["action"]),
            "target_type": str(data.get("target_type", "")),
            "target_id": str(data.get("target_id", "")),
            "details": dict(data.get("details") or {}),
            "ip_address": str(data.get("ip_address", "")),
            "created_at": data.get("created_at") or utc_now_iso(),
        }
        with self._db.connection() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (
                    log_id, actor_id, actor_name, actor_role, action,
                    target_type, target_id, details_json, ip_address, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    record["log_id"],
                    record["actor_id"],
                    record["actor_name"],
                    record["actor_role"],
                    record["action"],
                    record["target_type"],
                    record["target_id"],
                    json.dumps(record["details"]),
                    record["ip_address"],
                    record["created_at"],
                ),
            )
        return record

    def list_audit_logs(
        self,
        limit: int = 100,
        actor_role: str | None = None,
        action: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if actor_role and actor_role.strip():
            clauses.append("actor_role = ?")
            params.append(actor_role.strip())
        if action and action.strip():
            clauses.append("action = ?")
            params.append(action.strip())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM audit_logs {where_sql} ORDER BY created_at DESC LIMIT ?;"
        params.append(max(1, min(500, int(limit))))
        with self._db.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_dict(r) for r in rows]


class SQLiteSettingsRepository(SettingsRepository):
    """SQLite implementation of SettingsRepository."""

    def __init__(self, db: _SQLiteClient) -> None:
        self._db = db

    def get_setting(self, setting_key: str) -> dict[str, Any] | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM platform_settings WHERE setting_key = ?;", (setting_key,)
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["value_json"])

    def put_setting(self, setting_key: str, value: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        serialized = json.dumps(value)
        with self._db.connection() as conn:
            conn.execute(
                """
                INSERT INTO platform_settings (setting_key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(setting_key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at;
                """,
                (setting_key, serialized, now),
            )
        return dict(value)


def create_sqlite_repositories(db_path: str) -> RepositoryContainer:
    """Instantiate SQLite-backed repositories for local development."""
    db = _SQLiteClient(db_path)
    return RepositoryContainer(
        backend_name="local",
        users=SQLiteUserRepository(db),
        restaurants=SQLiteRestaurantRepository(db),
        food_items=SQLiteFoodItemRepository(db),
        orders=SQLiteOrderRepository(db),
        payments=SQLitePaymentRepository(db),
        coupons=SQLiteCouponRepository(db),
        audit_logs=SQLiteAuditLogRepository(db),
        settings=SQLiteSettingsRepository(db),
        health_check=db.health_check,
    )
