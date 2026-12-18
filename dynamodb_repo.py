"""Amazon DynamoDB repository implementations using boto3."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any, Callable, Mapping

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import BotoCoreError, ClientError

from app.aws.clients import create_dynamodb_client, create_dynamodb_resource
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


def _to_dynamodb(value: Any) -> Any:
    """Recursively convert Python floats to Decimal for DynamoDB compatibility."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _to_dynamodb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_dynamodb(v) for v in value]
    return value


def _from_dynamodb(value: Any) -> Any:
    """Recursively convert DynamoDB Decimal values back to native Python ints or floats."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _from_dynamodb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_from_dynamodb(v) for v in value]
    return value


def _collect_pages(operation: Callable[..., dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
    """Paginate through DynamoDB query or scan results safely."""
    items: list[dict[str, Any]] = []
    params = dict(kwargs)
    while True:
        resp = operation(**params)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        params["ExclusiveStartKey"] = last_key
    return items


def _build_update_expression(
    updates: dict[str, Any],
    allowed_fields: set[str],
    *,
    float_fields: set[str] | None = None,
    int_fields: set[str] | None = None,
    bool_fields: set[str] | None = None,
    include_updated_at: bool = True,
) -> tuple[str, dict[str, str], dict[str, Any]] | None:
    float_fields = float_fields or set()
    int_fields = int_fields or set()
    bool_fields = bool_fields or set()

    assignments: list[str] = []
    names: dict[str, str] = {}
    values: dict[str, Any] = {}
    idx = 0

    for key, raw_val in updates.items():
        if key not in allowed_fields:
            continue
        name_token = f"#f{idx}"
        val_token = f":v{idx}"
        names[name_token] = key

        if key in bool_fields:
            values[val_token] = bool(raw_val)
        elif key in int_fields:
            values[val_token] = int(raw_val)
        elif key in float_fields:
            values[val_token] = Decimal(str(round(float(raw_val), 2))) if raw_val is not None else None
        else:
            values[val_token] = _to_dynamodb(raw_val)

        assignments.append(f"{name_token} = {val_token}")
        idx += 1

    if not assignments:
        return None

    if include_updated_at:
        names["#updated_at"] = "updated_at"
        values[":updated_at"] = updates.get("updated_at") or utc_now_iso()
        assignments.append("#updated_at = :updated_at")

    return f"SET {', '.join(assignments)}", names, values


class DynamoDBUserRepository(UserRepository):
    """Amazon DynamoDB implementation of UserRepository."""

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

    def __init__(self, table: Any) -> None:
        self._table = table

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        user = _from_dynamodb(raw)
        user["email"] = str(user.get("email", "")).strip().lower()
        user.setdefault("phone", "")
        user.setdefault("address", "")
        user.setdefault("role", "customer")
        user.setdefault("profile_photo_url", "")
        user.setdefault("saved_addresses", [])
        user.setdefault("favorite_restaurants", [])
        user.setdefault("favorite_items", [])
        user["is_active"] = bool(user.get("is_active", True))
        user.setdefault("employee_id", "")
        user.setdefault("employee_role", "")
        user.setdefault("responsibilities", "")
        user.setdefault("assigned_restaurant_id", "")
        return user

    def create_user(self, user_data: dict[str, Any]) -> dict[str, Any]:
        normalized_email = str(user_data["email"]).strip().lower()
        if self.get_user_by_email(normalized_email) is not None:
            raise DuplicateEmailError("An account with this email already exists.")

        employee_id = str(user_data.get("employee_id", "")).strip().upper()
        if employee_id and self.get_user_by_employee_id(employee_id) is not None:
            raise DuplicateKeyError(f"Employee ID '{employee_id}' is already assigned.")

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
            self._table.put_item(
                Item=_to_dynamodb(record),
                ConditionExpression=Attr("user_id").not_exists(),
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code == "ConditionalCheckFailedException":
                raise DuplicateEmailError("An account with this email already exists.") from exc
            raise RepositoryError(f"DynamoDB error creating user: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"DynamoDB connection error creating user: {exc}") from exc
        return record

    def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        try:
            resp = self._table.get_item(Key={"user_id": user_id})
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to fetch user by ID: {exc}") from exc
        item = resp.get("Item")
        return self._normalize(item) if item else None

    def get_user_by_email(self, email: str | None) -> dict[str, Any] | None:
        normalized = (email or "").strip().lower()
        if not normalized:
            return None
        try:
            resp = self._table.query(
                IndexName="email-index",
                KeyConditionExpression=Key("email").eq(normalized),
                Limit=1,
            )
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to query user by email: {exc}") from exc
        items = resp.get("Items", [])
        return self._normalize(items[0]) if items else None

    def get_user_by_employee_id(self, employee_id: str) -> dict[str, Any] | None:
        normalized = employee_id.strip().upper()
        if not normalized:
            return None
        try:
            items = _collect_pages(
                self._table.scan,
                FilterExpression=Attr("employee_id").eq(normalized),
            )
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to query user by employee ID: {exc}") from exc
        for raw in items:
            user = self._normalize(raw)
            if str(user.get("employee_id", "")).strip().upper() == normalized:
                return user
        return None

    def update_user(self, user_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        if "employee_id" in updates and str(updates["employee_id"]).strip():
            emp_id = str(updates["employee_id"]).strip().upper()
            existing = self.get_user_by_employee_id(emp_id)
            if existing is not None and existing["user_id"] != user_id:
                raise DuplicateKeyError(f"Employee ID '{emp_id}' is already assigned.")
            updates = dict(updates)
            updates["employee_id"] = emp_id

        built = _build_update_expression(
            updates, self._UPDATABLE_FIELDS, bool_fields={"is_active"}
        )
        if built is None:
            return self.get_user_by_id(user_id)
        expr, names, values = built
        try:
            resp = self._table.update_item(
                Key={"user_id": user_id},
                UpdateExpression=expr,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression=Attr("user_id").exists(),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise RepositoryError(f"Failed to update user: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to update user: {exc}") from exc
        attrs = resp.get("Attributes")
        return self._normalize(attrs) if attrs else None

    def list_users(self, role: str | None = None) -> list[dict[str, Any]]:
        try:
            items = _collect_pages(self._table.scan)
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to list users: {exc}") from exc
        converted = [self._normalize(i) for i in items]
        if role and role.strip():
            target_role = role.strip()
            converted = [u for u in converted if u.get("role") == target_role]
        converted.sort(key=lambda u: u.get("created_at", ""), reverse=True)
        return converted


class DynamoDBRestaurantRepository(RestaurantRepository):
    """Amazon DynamoDB implementation of RestaurantRepository."""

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

    def __init__(self, table: Any, food_items_repo: DynamoDBFoodItemRepository | None = None) -> None:
        self._table = table
        self._food_items_repo = food_items_repo

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        item = _from_dynamodb(raw)
        item["is_active"] = bool(item.get("is_active", True))
        item["delivery_time_mins"] = int(item.get("delivery_time_mins", 30))
        item["rating"] = round(float(item.get("rating", 4.5)), 1)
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
        try:
            self._table.put_item(
                Item=_to_dynamodb(record),
                ConditionExpression=Attr("restaurant_id").not_exists(),
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise DuplicateKeyError(
                    f"Restaurant '{record['restaurant_id']}' already exists."
                ) from exc
            raise RepositoryError(f"Failed to create restaurant: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to create restaurant: {exc}") from exc
        return record

    def get_restaurant_by_id(self, restaurant_id: str) -> dict[str, Any] | None:
        try:
            resp = self._table.get_item(Key={"restaurant_id": restaurant_id})
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to fetch restaurant: {exc}") from exc
        item = resp.get("Item")
        return self._normalize(item) if item else None

    def list_restaurants(
        self, active_only: bool = False, search: str = "", cuisine: str = ""
    ) -> list[dict[str, Any]]:
        try:
            raw_items = _collect_pages(self._table.scan)
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to list restaurants: {exc}") from exc

        clean_cuisine = cuisine.strip().lower()
        clean_search = search.strip().lower()
        results: list[dict[str, Any]] = []

        for raw in raw_items:
            rest = self._normalize(raw)
            if active_only and not rest["is_active"]:
                continue
            if clean_cuisine and rest.get("cuisine", "").lower() != clean_cuisine:
                continue
            if clean_search:
                haystack = (
                    f"{rest.get('name', '')} {rest.get('cuisine', '')} {rest.get('description', '')}"
                ).lower()
                if clean_search not in haystack:
                    continue
            results.append(rest)

        results.sort(key=lambda r: (-r["rating"], r["name"].lower()))
        return results

    def update_restaurant(self, restaurant_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        built = _build_update_expression(
            updates,
            self._UPDATABLE_FIELDS,
            float_fields={"rating"},
            int_fields={"delivery_time_mins"},
            bool_fields={"is_active"},
        )
        if built is None:
            return self.get_restaurant_by_id(restaurant_id)
        expr, names, values = built
        try:
            resp = self._table.update_item(
                Key={"restaurant_id": restaurant_id},
                UpdateExpression=expr,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression=Attr("restaurant_id").exists(),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise RepositoryError(f"Failed to update restaurant: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to update restaurant: {exc}") from exc
        attrs = resp.get("Attributes")
        return self._normalize(attrs) if attrs else None

    def delete_restaurant(self, restaurant_id: str) -> bool:
        try:
            self._table.delete_item(
                Key={"restaurant_id": restaurant_id},
                ConditionExpression=Attr("restaurant_id").exists(),
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise RepositoryError(f"Failed to delete restaurant: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to delete restaurant: {exc}") from exc
        if self._food_items_repo is not None:
            self._food_items_repo.delete_food_items_by_restaurant(restaurant_id)
        return True


class DynamoDBFoodItemRepository(FoodItemRepository):
    """Amazon DynamoDB implementation of FoodItemRepository."""

    _UPDATABLE_FIELDS = {
        "restaurant_id",
        "name",
        "category",
        "description",
        "price",
        "discounted_price",
        "effective_price",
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

    def __init__(self, table: Any, restaurants_table: Any) -> None:
        self._table = table
        self._restaurants_table = restaurants_table

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        item = _from_dynamodb(raw)
        price = round(float(item.get("price", 0.0)), 2)
        raw_disc = item.get("discounted_price")
        disc = round(float(raw_disc), 2) if raw_disc is not None else None
        if disc is not None and (disc <= 0 or disc >= price):
            disc = None
        reviews = list(item.get("reviews") or [])
        review_count = int(item.get("review_count") or len(reviews))
        raw_rating = item.get("rating")
        rating = round(float(raw_rating), 1) if raw_rating is not None and review_count > 0 else None
        item["price"] = price
        item["discounted_price"] = disc
        item["effective_price"] = disc if disc is not None else price
        item["prep_time_mins"] = int(item.get("prep_time_mins") or 20)
        item["is_veg"] = bool(item.get("is_veg", False))
        item["is_available"] = bool(item.get("is_available", True))
        item["is_featured"] = bool(item.get("is_featured", False))
        item["currency"] = str(item.get("currency") or "USD").strip().upper() or "USD"
        item["reviews"] = reviews
        item["review_count"] = review_count
        item["rating"] = rating
        return item

    def create_food_item(self, data: dict[str, Any]) -> dict[str, Any]:
        restaurant_id = str(data["restaurant_id"])
        try:
            rest_resp = self._restaurants_table.get_item(Key={"restaurant_id": restaurant_id})
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to validate restaurant reference: {exc}") from exc
        if "Item" not in rest_resp:
            raise RepositoryError("Invalid restaurant reference for food item.")

        clean_category = str(data.get("category", "")).strip()
        if not clean_category:
            raise RepositoryError("Category is required for food item.")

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
            "restaurant_id": restaurant_id,
            "name": str(data["name"]).strip(),
            "category": clean_category,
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
            self._table.put_item(
                Item=_to_dynamodb(record),
                ConditionExpression=Attr("item_id").not_exists(),
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise DuplicateKeyError(f"Food item '{record['item_id']}' already exists.") from exc
            raise RepositoryError(f"Failed to create food item: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to create food item: {exc}") from exc
        return record

    def get_food_item_by_id(self, item_id: str) -> dict[str, Any] | None:
        try:
            resp = self._table.get_item(Key={"item_id": item_id})
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to fetch food item: {exc}") from exc
        item = resp.get("Item")
        return self._normalize(item) if item else None

    def list_food_items(
        self,
        restaurant_id: str | None = None,
        category: str | None = None,
        available_only: bool = False,
        search: str = "",
    ) -> list[dict[str, Any]]:
        try:
            if restaurant_id:
                raw_items = _collect_pages(
                    self._table.query,
                    IndexName="restaurant-index",
                    KeyConditionExpression=Key("restaurant_id").eq(restaurant_id),
                )
            else:
                raw_items = _collect_pages(self._table.scan)
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to list food items: {exc}") from exc

        clean_cat = (category or "").strip().lower()
        clean_search = search.strip().lower()
        results: list[dict[str, Any]] = []

        for raw in raw_items:
            item = self._normalize(raw)
            if clean_cat and item.get("category", "").lower() != clean_cat:
                continue
            if available_only and not item["is_available"]:
                continue
            if clean_search:
                haystack = (
                    f"{item.get('name', '')} {item.get('description', '')} {item.get('category', '')}"
                ).lower()
                if clean_search not in haystack:
                    continue
            results.append(item)

        results.sort(
            key=lambda i: (
                not i.get("is_featured", False),
                i.get("category", "").lower(),
                i.get("name", "").lower(),
            )
        )
        return results

    def update_food_item(self, item_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        normalized_updates = dict(updates)
        if "restaurant_id" in normalized_updates:
            rest_id = str(normalized_updates["restaurant_id"])
            try:
                rest_resp = self._restaurants_table.get_item(Key={"restaurant_id": rest_id})
            except (ClientError, BotoCoreError) as exc:
                raise RepositoryError(f"Failed to validate restaurant reference: {exc}") from exc
            if "Item" not in rest_resp:
                raise RepositoryError("Invalid restaurant reference for food item.")

        if "price" in normalized_updates or "discounted_price" in normalized_updates:
            current = self.get_food_item_by_id(item_id)
            if current is None:
                return None
            new_price = round(
                float(normalized_updates.get("price", current["price"])), 2
            )
            raw_disc = (
                normalized_updates["discounted_price"]
                if "discounted_price" in normalized_updates
                else current.get("discounted_price")
            )
            disc = round(float(raw_disc), 2) if raw_disc is not None else None
            if disc is not None and (disc <= 0 or disc >= new_price):
                disc = None
            normalized_updates["price"] = new_price
            normalized_updates["discounted_price"] = disc
            normalized_updates["effective_price"] = disc if disc is not None else new_price

        built = _build_update_expression(
            normalized_updates,
            self._UPDATABLE_FIELDS,
            float_fields={"price", "discounted_price", "effective_price", "rating"},
            int_fields={"prep_time_mins", "review_count"},
            bool_fields={"is_veg", "is_available", "is_featured"},
        )
        if built is None:
            return self.get_food_item_by_id(item_id)
        expr, names, values = built
        try:
            resp = self._table.update_item(
                Key={"item_id": item_id},
                UpdateExpression=expr,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression=Attr("item_id").exists(),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise RepositoryError(f"Failed to update food item: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to update food item: {exc}") from exc
        attrs = resp.get("Attributes")
        return self._normalize(attrs) if attrs else None

    def delete_food_item(self, item_id: str) -> bool:
        try:
            self._table.delete_item(
                Key={"item_id": item_id},
                ConditionExpression=Attr("item_id").exists(),
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise RepositoryError(f"Failed to delete food item: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to delete food item: {exc}") from exc

    def delete_food_items_by_restaurant(self, restaurant_id: str) -> int:
        items = self.list_food_items(restaurant_id=restaurant_id)
        if not items:
            return 0
        try:
            with self._table.batch_writer() as batch:
                for item in items:
                    batch.delete_item(Key={"item_id": item["item_id"]})
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to delete restaurant food items: {exc}") from exc
        return len(items)


class DynamoDBOrderRepository(OrderRepository):
    """Amazon DynamoDB implementation of OrderRepository."""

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

    def __init__(self, table: Any) -> None:
        self._table = table

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        order = _from_dynamodb(raw)
        order["subtotal"] = round(float(order.get("subtotal", 0.0)), 2)
        order["discount_amount"] = round(float(order.get("discount_amount", 0.0)), 2)
        order.setdefault("coupon_code", "")
        order.setdefault("notes", "")
        order["delivery_fee"] = round(float(order.get("delivery_fee", 0.0)), 2)
        order["tax"] = round(float(order.get("tax", 0.0)), 2)
        order["total_amount"] = round(float(order.get("total_amount", 0.0)), 2)
        order["currency"] = str(order.get("currency") or "USD").strip().upper() or "USD"
        order.setdefault("payment_status", "Pending")
        order.setdefault("transaction_id", "")
        order.setdefault("receipt_number", "")
        order.setdefault("assigned_employee_id", "")
        order.setdefault("assigned_employee_name", "")
        order.setdefault("delivery_partner", {})
        order.setdefault("tracking_data", {})

        normalized_items: list[dict[str, Any]] = []
        for entry in order.get("items", []):
            norm_entry = dict(entry)
            norm_entry["quantity"] = int(norm_entry.get("quantity", 1))
            norm_entry["unit_price"] = round(float(norm_entry.get("unit_price", 0.0)), 2)
            norm_entry["line_total"] = round(float(norm_entry.get("line_total", 0.0)), 2)
            normalized_items.append(norm_entry)
        order["items"] = normalized_items
        order.setdefault("status_history", [])
        order.setdefault("notification_log", [])
        return order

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
        try:
            self._table.put_item(
                Item=_to_dynamodb(record),
                ConditionExpression=Attr("order_id").not_exists(),
            )
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to create order: {exc}") from exc
        return record

    def get_order_by_id(self, order_id: str) -> dict[str, Any] | None:
        try:
            resp = self._table.get_item(Key={"order_id": order_id})
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to fetch order: {exc}") from exc
        item = resp.get("Item")
        return self._normalize(item) if item else None

    def list_orders_by_user(self, user_id: str) -> list[dict[str, Any]]:
        try:
            raw_items = _collect_pages(
                self._table.query,
                IndexName="user-orders-index",
                KeyConditionExpression=Key("user_id").eq(user_id),
                ScanIndexForward=False,
            )
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to query customer orders: {exc}") from exc
        orders = [self._normalize(o) for o in raw_items]
        orders.sort(key=lambda o: o.get("created_at", ""), reverse=True)
        return orders

    def list_all_orders(self, status: str | None = None) -> list[dict[str, Any]]:
        clean_status = (status or "").strip()
        try:
            if clean_status:
                raw_items = _collect_pages(
                    self._table.query,
                    IndexName="status-orders-index",
                    KeyConditionExpression=Key("status").eq(clean_status),
                    ScanIndexForward=False,
                )
            else:
                raw_items = _collect_pages(self._table.scan)
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to list orders: {exc}") from exc
        orders = [self._normalize(o) for o in raw_items]
        orders.sort(key=lambda o: o.get("created_at", ""), reverse=True)
        return orders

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
        built = _build_update_expression(updates, self._UPDATABLE_FIELDS)
        if built is None:
            return self.get_order_by_id(order_id)
        expr, names, values = built
        try:
            resp = self._table.update_item(
                Key={"order_id": order_id},
                UpdateExpression=expr,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression=Attr("order_id").exists(),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise RepositoryError(f"Failed to update order: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to update order: {exc}") from exc
        attrs = resp.get("Attributes")
        return self._normalize(attrs) if attrs else None


class DynamoDBPaymentRepository(PaymentRepository):
    """Amazon DynamoDB implementation of PaymentRepository."""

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

    def __init__(self, table: Any) -> None:
        self._table = table

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        item = _from_dynamodb(raw)
        item["amount"] = round(float(item.get("amount", 0.0)), 2)
        item["refund_amount"] = round(float(item.get("refund_amount", 0.0)), 2)
        item.setdefault("gateway_mode", "sandbox")
        item.setdefault("gateway_order_id", "")
        item.setdefault("refund_reference", "")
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
        try:
            self._table.put_item(
                Item=_to_dynamodb(record),
                ConditionExpression=Attr("payment_id").not_exists(),
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise DuplicateKeyError(f"Payment '{record['payment_id']}' already exists.") from exc
            raise RepositoryError(f"Failed to create payment: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to create payment: {exc}") from exc
        return record

    def get_payment_by_id(self, payment_id: str) -> dict[str, Any] | None:
        try:
            resp = self._table.get_item(Key={"payment_id": payment_id})
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to fetch payment: {exc}") from exc
        item = resp.get("Item")
        return self._normalize(item) if item else None

    def get_payment_by_order_id(self, order_id: str) -> dict[str, Any] | None:
        try:
            items = _collect_pages(
                self._table.query,
                IndexName="order-payments-index",
                KeyConditionExpression=Key("order_id").eq(order_id),
            )
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to query order payment: {exc}") from exc
        if not items:
            return None
        normalized = [self._normalize(i) for i in items]
        normalized.sort(key=lambda p: p.get("created_at", ""), reverse=True)
        return normalized[0]

    def list_payments_by_user(self, user_id: str) -> list[dict[str, Any]]:
        try:
            raw_items = _collect_pages(
                self._table.query,
                IndexName="user-payments-index",
                KeyConditionExpression=Key("user_id").eq(user_id),
                ScanIndexForward=False,
            )
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to list customer payments: {exc}") from exc
        rows = [self._normalize(i) for i in raw_items]
        rows.sort(key=lambda p: p.get("created_at", ""), reverse=True)
        return rows

    def list_all_payments(self, status: str | None = None) -> list[dict[str, Any]]:
        clean_status = (status or "").strip()
        try:
            if clean_status:
                raw_items = _collect_pages(
                    self._table.query,
                    IndexName="status-payments-index",
                    KeyConditionExpression=Key("status").eq(clean_status),
                    ScanIndexForward=False,
                )
            else:
                raw_items = _collect_pages(self._table.scan)
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to list payments: {exc}") from exc
        rows = [self._normalize(i) for i in raw_items]
        rows.sort(key=lambda p: p.get("created_at", ""), reverse=True)
        return rows

    def update_payment(self, payment_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        built = _build_update_expression(
            updates, self._UPDATABLE_FIELDS, float_fields={"refund_amount"}
        )
        if built is None:
            return self.get_payment_by_id(payment_id)
        expr, names, values = built
        try:
            resp = self._table.update_item(
                Key={"payment_id": payment_id},
                UpdateExpression=expr,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression=Attr("payment_id").exists(),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise RepositoryError(f"Failed to update payment: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to update payment: {exc}") from exc
        attrs = resp.get("Attributes")
        return self._normalize(attrs) if attrs else None


class DynamoDBCouponRepository(CouponRepository):
    """Amazon DynamoDB implementation of CouponRepository."""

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

    def __init__(self, table: Any) -> None:
        self._table = table

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        item = _from_dynamodb(raw)
        item["discount_value"] = round(float(item.get("discount_value", 0.0)), 2)
        item["min_order_amount"] = round(float(item.get("min_order_amount", 0.0)), 2)
        item["max_discount"] = round(float(item.get("max_discount", 0.0)), 2)
        item["is_active"] = bool(item.get("is_active", True))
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
            self._table.put_item(
                Item=_to_dynamodb(record),
                ConditionExpression=Attr("code").not_exists(),
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise DuplicateKeyError(f"Coupon '{record['code']}' already exists.") from exc
            raise RepositoryError(f"Failed to create coupon: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to create coupon: {exc}") from exc
        return record

    def get_coupon_by_code(self, code: str | None) -> dict[str, Any] | None:
        normalized = (code or "").strip().upper()
        if not normalized:
            return None
        try:
            resp = self._table.get_item(Key={"code": normalized})
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to fetch coupon: {exc}") from exc
        item = resp.get("Item")
        return self._normalize(item) if item else None

    def list_coupons(self, active_only: bool = False) -> list[dict[str, Any]]:
        try:
            raw_items = _collect_pages(self._table.scan)
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to list coupons: {exc}") from exc
        rows = [self._normalize(i) for i in raw_items]
        if active_only:
            rows = [c for c in rows if c["is_active"]]
        rows.sort(key=lambda c: c.get("created_at", ""), reverse=True)
        return rows

    def update_coupon(self, code: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        normalized = code.strip().upper()
        built = _build_update_expression(
            updates,
            self._UPDATABLE_FIELDS,
            float_fields={"discount_value", "min_order_amount", "max_discount"},
            int_fields={"usage_count"},
            bool_fields={"is_active"},
        )
        if built is None:
            return self.get_coupon_by_code(normalized)
        expr, names, values = built
        try:
            resp = self._table.update_item(
                Key={"code": normalized},
                UpdateExpression=expr,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression=Attr("code").exists(),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise RepositoryError(f"Failed to update coupon: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to update coupon: {exc}") from exc
        attrs = resp.get("Attributes")
        return self._normalize(attrs) if attrs else None

    def delete_coupon(self, code: str | None) -> bool:
        normalized = (code or "").strip().upper()
        if not normalized:
            return False
        try:
            self._table.delete_item(
                Key={"code": normalized},
                ConditionExpression=Attr("code").exists(),
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise RepositoryError(f"Failed to delete coupon: {exc}") from exc
        except BotoCoreError as exc:
            raise RepositoryError(f"Failed to delete coupon: {exc}") from exc


class DynamoDBAuditLogRepository(AuditLogRepository):
    """Amazon DynamoDB implementation of AuditLogRepository."""

    def __init__(self, table: Any) -> None:
        self._table = table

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
        try:
            self._table.put_item(Item=_to_dynamodb(record))
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to write audit log: {exc}") from exc
        return record

    def list_audit_logs(
        self,
        limit: int = 100,
        actor_role: str | None = None,
        action: str | None = None,
    ) -> list[dict[str, Any]]:
        try:
            raw_items = _collect_pages(self._table.scan)
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to list audit logs: {exc}") from exc
        rows = [_from_dynamodb(i) for i in raw_items]
        if actor_role and actor_role.strip():
            rows = [r for r in rows if r.get("actor_role") == actor_role.strip()]
        if action and action.strip():
            rows = [r for r in rows if r.get("action") == action.strip()]
        rows.sort(key=lambda r: r.get("created_at", ""), reverse=True)
        return rows[: max(1, min(500, int(limit)))]


class DynamoDBSettingsRepository(SettingsRepository):
    """Amazon DynamoDB implementation of SettingsRepository."""

    def __init__(self, table: Any) -> None:
        self._table = table

    def get_setting(self, setting_key: str) -> dict[str, Any] | None:
        try:
            resp = self._table.get_item(Key={"setting_key": setting_key})
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to fetch setting '{setting_key}': {exc}") from exc
        item = resp.get("Item")
        if not item:
            return None
        return _from_dynamodb(item.get("value", {}))

    def put_setting(self, setting_key: str, value: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "setting_key": setting_key,
            "value": _to_dynamodb(value),
            "updated_at": utc_now_iso(),
        }
        try:
            self._table.put_item(Item=payload)
        except (ClientError, BotoCoreError) as exc:
            raise RepositoryError(f"Failed to save setting '{setting_key}': {exc}") from exc
        return dict(value)


def create_dynamodb_repositories(
    config: Mapping[str, Any],
    *,
    resource: Any | None = None,
    client: Any | None = None,
) -> RepositoryContainer:
    """Instantiate Amazon DynamoDB repositories for all platform tables."""
    ddb_resource = resource or create_dynamodb_resource(config)
    ddb_client = client or create_dynamodb_client(config)

    users_table_name = str(config.get("USERS_TABLE", "Users"))
    restaurants_table_name = str(config.get("RESTAURANTS_TABLE", "Restaurants"))
    food_items_table_name = str(config.get("FOOD_ITEMS_TABLE", "FoodItems"))
    orders_table_name = str(config.get("ORDERS_TABLE", "Orders"))
    payments_table_name = str(config.get("PAYMENTS_TABLE", "Payments"))
    coupons_table_name = str(config.get("COUPONS_TABLE", "Coupons"))
    audit_logs_table_name = str(config.get("AUDIT_LOGS_TABLE", "AuditLogs"))
    settings_table_name = str(config.get("SETTINGS_TABLE", "PlatformSettings"))

    restaurants_table = ddb_resource.Table(restaurants_table_name)
    food_items_repo = DynamoDBFoodItemRepository(
        ddb_resource.Table(food_items_table_name), restaurants_table
    )
    restaurants_repo = DynamoDBRestaurantRepository(
        restaurants_table, food_items_repo=food_items_repo
    )

    def health_check() -> dict[str, Any]:
        table_statuses: dict[str, str] = {}
        try:
            for tname in (
                users_table_name,
                restaurants_table_name,
                food_items_table_name,
                orders_table_name,
                payments_table_name,
                coupons_table_name,
                audit_logs_table_name,
                settings_table_name,
            ):
                desc = ddb_client.describe_table(TableName=tname)
                table_statuses[tname] = desc["Table"]["TableStatus"]
            all_active = all(st == "ACTIVE" for st in table_statuses.values())
            return {
                "backend": "dynamodb",
                "region": str(config.get("AWS_REGION", "us-east-1")),
                "status": "ok" if all_active else "degraded",
                "tables": table_statuses,
            }
        except (ClientError, BotoCoreError) as exc:
            return {
                "backend": "dynamodb",
                "region": str(config.get("AWS_REGION", "us-east-1")),
                "status": "error",
                "error": str(exc),
            }

    return RepositoryContainer(
        backend_name="dynamodb",
        users=DynamoDBUserRepository(ddb_resource.Table(users_table_name)),
        restaurants=restaurants_repo,
        food_items=food_items_repo,
        orders=DynamoDBOrderRepository(ddb_resource.Table(orders_table_name)),
        payments=DynamoDBPaymentRepository(ddb_resource.Table(payments_table_name)),
        coupons=DynamoDBCouponRepository(ddb_resource.Table(coupons_table_name)),
        audit_logs=DynamoDBAuditLogRepository(ddb_resource.Table(audit_logs_table_name)),
        settings=DynamoDBSettingsRepository(ddb_resource.Table(settings_table_name)),
        health_check=health_check,
    )
