"""Restaurant and food menu discovery, search, and filtering services."""

from __future__ import annotations

from typing import Any

from app.repositories.base import FoodItemRepository, RepositoryContainer, RestaurantRepository
from app.utils.validators import (
    FOOD_CATEGORIES,
    validate_image_url,
    validate_optional_discounted_price,
    validate_positive_int,
    validate_price,
    validate_required_text,
)


def get_featured_catalog(
    restaurant_repo: RestaurantRepository,
    food_repo: FoodItemRepository,
    limit: int = 12,
    categories: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Return active featured restaurants, highlighted dishes, and active categories."""
    restaurants = restaurant_repo.list_restaurants(active_only=True)[:limit]
    dishes = food_repo.list_food_items(available_only=True)
    inr_featured = [d for d in dishes if d.get("is_featured") and d.get("currency") == "INR"]
    other_featured = [d for d in dishes if d.get("is_featured") and d.get("currency") != "INR"]
    featured_dishes = (inr_featured[:6] + other_featured[:3]) or dishes[:9]
    rest_names = {r["restaurant_id"]: r["name"] for r in restaurants}
    for d in featured_dishes:
        d["restaurant_name"] = rest_names.get(d["restaurant_id"], "")
    return {
        "restaurants": restaurants,
        "dishes": featured_dishes,
        "categories": list(categories) if categories else list(FOOD_CATEGORIES),
    }


def search_restaurants_and_dishes(
    restaurant_repo: RestaurantRepository,
    food_repo: FoodItemRepository,
    *,
    query: str = "",
    cuisine: str = "",
    category: str = "",
    diet: str = "",
    categories: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Search active restaurants and food items by keyword, cuisine, category, or diet."""
    clean_query = query.strip().lower()
    clean_cuisine = cuisine.strip()
    clean_category = category.strip()
    clean_diet = diet.strip().lower()

    all_active_restaurants = restaurant_repo.list_restaurants(active_only=True)
    all_cuisines = sorted({r["cuisine"] for r in all_active_restaurants if r.get("cuisine")})
    active_rest_map = {r["restaurant_id"]: r for r in all_active_restaurants}

    all_available_items = food_repo.list_food_items(available_only=True)
    items_by_restaurant: dict[str, list[dict[str, Any]]] = {}
    for item in all_available_items:
        items_by_restaurant.setdefault(item["restaurant_id"], []).append(item)

    matched_restaurants: list[dict[str, Any]] = []
    matched_dishes: list[dict[str, Any]] = []

    for rest in all_active_restaurants:
        if clean_cuisine and rest.get("cuisine", "").lower() != clean_cuisine.lower():
            continue

        rest_items = items_by_restaurant.get(rest["restaurant_id"], [])

        def _diet_ok(item: dict[str, Any]) -> bool:
            if clean_diet == "veg":
                return bool(item.get("is_veg", False))
            if clean_diet == "nonveg":
                return not bool(item.get("is_veg", False))
            return True

        diet_filtered_items = [i for i in rest_items if _diet_ok(i)]
        if clean_diet and not diet_filtered_items:
            continue

        if clean_category:
            cat_matches = [
                i
                for i in diet_filtered_items
                if i.get("category", "").lower() == clean_category.lower()
            ]
            if not cat_matches and (
                clean_diet or rest.get("cuisine", "").lower() != clean_category.lower()
            ):
                continue

        if clean_query:
            rest_text = (
                f"{rest.get('name', '')} {rest.get('cuisine', '')} {rest.get('description', '')}"
            ).lower()
            dish_match = any(
                clean_query
                in f"{i.get('name', '')} {i.get('category', '')} {i.get('description', '')}".lower()
                for i in diet_filtered_items
            )
            if (clean_diet and not dish_match) or (
                not clean_diet and clean_query not in rest_text and not dish_match
            ):
                continue

        enriched = dict(rest)
        enriched["dish_count"] = len(diet_filtered_items if clean_diet else rest_items)
        enriched["categories"] = sorted({i.get("category", "") for i in rest_items if i.get("category")})
        matched_restaurants.append(enriched)

        for item in diet_filtered_items:
            if clean_category and item.get("category", "").lower() != clean_category.lower():
                continue
            if clean_query:
                haystack = (
                    f"{item.get('name', '')} {item.get('category', '')} {item.get('description', '')} {rest.get('name', '')}"
                ).lower()
                if clean_query not in haystack:
                    continue
            dish_copy = dict(item)
            dish_copy["restaurant_name"] = rest["name"]
            matched_dishes.append(dish_copy)

    return {
        "restaurants": matched_restaurants,
        "dishes": matched_dishes,
        "cuisines": all_cuisines,
        "categories": list(categories) if categories else list(FOOD_CATEGORIES),
    }


def get_restaurant_menu(
    restaurant_repo: RestaurantRepository,
    food_repo: FoodItemRepository,
    restaurant_id: str,
    *,
    category: str = "",
    search: str = "",
    veg_only: bool = False,
    diet: str = "",
    include_inactive: bool = False,
) -> dict[str, Any] | None:
    """Fetch a restaurant and its filtered menu grouped by food category."""
    restaurant = restaurant_repo.get_restaurant_by_id(restaurant_id)
    if restaurant is None:
        return None
    if not include_inactive and not restaurant.get("is_active", True):
        return None

    all_items = food_repo.list_food_items(
        restaurant_id=restaurant_id,
        available_only=not include_inactive,
    )
    menu_categories = sorted({item["category"] for item in all_items if item.get("category")})

    clean_cat = category.strip().lower()
    clean_search = search.strip().lower()
    clean_diet = diet.strip().lower()
    if veg_only and not clean_diet:
        clean_diet = "veg"

    filtered_items: list[dict[str, Any]] = []
    for item in all_items:
        if clean_cat and item.get("category", "").lower() != clean_cat:
            continue
        if clean_diet == "veg" and not item.get("is_veg", False):
            continue
        if clean_diet == "nonveg" and item.get("is_veg", False):
            continue
        if clean_search:
            haystack = f"{item.get('name', '')} {item.get('description', '')} {item.get('category', '')}".lower()
            if clean_search not in haystack:
                continue
        dish_copy = dict(item)
        dish_copy["restaurant_name"] = restaurant["name"]
        filtered_items.append(dish_copy)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in filtered_items:
        grouped.setdefault(item.get("category", "Other"), []).append(item)

    return {
        "restaurant": restaurant,
        "items": filtered_items,
        "menu_by_category": grouped,
        "menu_categories": menu_categories,
    }


def _validate_rating(value: str | float | int | None, default: float = 4.5) -> float:
    if value is None or str(value).strip() == "":
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Rating must be a valid number between 1.0 and 5.0.") from exc
    if parsed < 1.0 or parsed > 5.0:
        raise ValueError("Rating must be between 1.0 and 5.0.")
    return round(parsed, 1)


def _validate_restaurant_payload(
    *,
    name: str | None,
    cuisine: str | None,
    description: str | None,
    image_url: str | None,
    logo_url: str | None = "",
    address: str | None,
    phone: str | None,
    delivery_time_mins: str | int | None,
    rating: str | float | int | None,
    is_active: bool,
) -> dict[str, Any]:
    return {
        "name": validate_required_text(name, "Restaurant name", min_len=2, max_len=120),
        "cuisine": validate_required_text(cuisine, "Cuisine", min_len=2, max_len=60),
        "description": (description or "").strip()[:500],
        "image_url": validate_image_url(image_url),
        "logo_url": validate_image_url(logo_url),
        "address": validate_required_text(address, "Address", min_len=4, max_len=250),
        "phone": (phone or "").strip()[:30],
        "delivery_time_mins": validate_positive_int(
            delivery_time_mins or 30, "Delivery time (mins)", minimum=5, maximum=180
        ),
        "rating": _validate_rating(rating, default=4.5),
        "is_active": bool(is_active),
    }


def create_restaurant_admin(
    restaurant_repo: RestaurantRepository,
    *,
    name: str | None,
    cuisine: str | None,
    description: str | None,
    image_url: str | None,
    logo_url: str | None = "",
    address: str | None,
    phone: str | None,
    delivery_time_mins: str | int | None,
    rating: str | float | int | None,
    is_active: bool = True,
) -> dict[str, Any]:
    """Validate and persist a new restaurant."""
    payload = _validate_restaurant_payload(
        name=name,
        cuisine=cuisine,
        description=description,
        image_url=image_url,
        logo_url=logo_url,
        address=address,
        phone=phone,
        delivery_time_mins=delivery_time_mins,
        rating=rating,
        is_active=is_active,
    )
    return restaurant_repo.create_restaurant(payload)


def update_restaurant_admin(
    restaurant_repo: RestaurantRepository,
    restaurant_id: str,
    *,
    name: str | None,
    cuisine: str | None,
    description: str | None,
    image_url: str | None,
    logo_url: str | None = "",
    address: str | None,
    phone: str | None,
    delivery_time_mins: str | int | None,
    rating: str | float | int | None,
    is_active: bool,
) -> dict[str, Any]:
    """Validate and update an existing restaurant."""
    if restaurant_repo.get_restaurant_by_id(restaurant_id) is None:
        raise ValueError("Restaurant not found.")
    payload = _validate_restaurant_payload(
        name=name,
        cuisine=cuisine,
        description=description,
        image_url=image_url,
        logo_url=logo_url,
        address=address,
        phone=phone,
        delivery_time_mins=delivery_time_mins,
        rating=rating,
        is_active=is_active,
    )
    updated = restaurant_repo.update_restaurant(restaurant_id, payload)
    if updated is None:
        raise ValueError("Restaurant not found.")
    return updated


def delete_restaurant_admin(repos: RepositoryContainer, restaurant_id: str) -> bool:
    """Delete a restaurant and all of its food items across any storage backend."""
    if repos.restaurants.get_restaurant_by_id(restaurant_id) is None:
        return False
    repos.food_items.delete_food_items_by_restaurant(restaurant_id)
    return repos.restaurants.delete_restaurant(restaurant_id)


def _validate_food_item_payload(
    restaurant_repo: RestaurantRepository,
    *,
    restaurant_id: str | None,
    name: str | None,
    category: str | None,
    description: str | None,
    price: str | float | int | None,
    discounted_price: str | float | int | None = None,
    image_url: str | None,
    is_veg: bool,
    is_available: bool,
    prep_time_mins: str | int | None = 20,
    is_featured: bool = False,
) -> dict[str, Any]:
    clean_rest_id = validate_required_text(restaurant_id, "Restaurant", min_len=1, max_len=100)
    restaurant = restaurant_repo.get_restaurant_by_id(clean_rest_id)
    if restaurant is None:
        raise ValueError("Selected restaurant does not exist.")

    clean_category = validate_required_text(category, "Category", min_len=2, max_len=60)
    regular_price = validate_price(price, "Dish price")
    sale_price = validate_optional_discounted_price(regular_price, discounted_price)
    prep_mins = validate_positive_int(
        prep_time_mins if str(prep_time_mins or "").strip() else 20,
        "Preparation time (mins)",
        minimum=3,
        maximum=180,
    )
    return {
        "restaurant_id": clean_rest_id,
        "name": validate_required_text(name, "Dish name", min_len=2, max_len=120),
        "category": clean_category,
        "description": (description or "").strip()[:500],
        "price": regular_price,
        "discounted_price": sale_price,
        "image_url": validate_image_url(image_url),
        "is_veg": bool(is_veg),
        "is_available": bool(is_available),
        "prep_time_mins": prep_mins,
        "is_featured": bool(is_featured),
        "currency": str(restaurant.get("currency") or "USD").strip().upper() or "USD",
    }


def create_food_item_admin(
    repos: RepositoryContainer,
    *,
    restaurant_id: str | None,
    name: str | None,
    category: str | None,
    description: str | None,
    price: str | float | int | None,
    discounted_price: str | float | int | None = None,
    image_url: str | None,
    is_veg: bool = False,
    is_available: bool = True,
    prep_time_mins: str | int | None = 20,
    is_featured: bool = False,
) -> dict[str, Any]:
    """Validate and create a new menu food item."""
    payload = _validate_food_item_payload(
        repos.restaurants,
        restaurant_id=restaurant_id,
        name=name,
        category=category,
        description=description,
        price=price,
        discounted_price=discounted_price,
        image_url=image_url,
        is_veg=is_veg,
        is_available=is_available,
        prep_time_mins=prep_time_mins,
        is_featured=is_featured,
    )
    return repos.food_items.create_food_item(payload)


def update_food_item_admin(
    repos: RepositoryContainer,
    item_id: str,
    *,
    restaurant_id: str | None,
    name: str | None,
    category: str | None,
    description: str | None,
    price: str | float | int | None,
    discounted_price: str | float | int | None = None,
    image_url: str | None,
    is_veg: bool,
    is_available: bool,
    prep_time_mins: str | int | None = 20,
    is_featured: bool = False,
) -> dict[str, Any]:
    """Validate and update an existing menu food item."""
    if repos.food_items.get_food_item_by_id(item_id) is None:
        raise ValueError("Food item not found.")
    payload = _validate_food_item_payload(
        repos.restaurants,
        restaurant_id=restaurant_id,
        name=name,
        category=category,
        description=description,
        price=price,
        discounted_price=discounted_price,
        image_url=image_url,
        is_veg=is_veg,
        is_available=is_available,
        prep_time_mins=prep_time_mins,
        is_featured=is_featured,
    )
    updated = repos.food_items.update_food_item(item_id, payload)
    if updated is None:
        raise ValueError("Food item not found.")
    return updated


def delete_food_item_admin(food_repo: FoodItemRepository, item_id: str) -> bool:
    """Delete a food item by ID."""
    return food_repo.delete_food_item(item_id)


def add_food_item_review(
    food_repo: FoodItemRepository,
    *,
    item_id: str,
    user_id: str,
    user_name: str,
    rating: int | str | None,
    comment: str | None = "",
) -> dict[str, Any]:
    """Record a verified customer rating/review on a dish and recompute average rating."""
    item = food_repo.get_food_item_by_id(item_id)
    if item is None:
        raise ValueError("Dish not found.")

    stars = validate_positive_int(rating, "Rating", minimum=1, maximum=5)
    clean_comment = (comment or "").strip()[:300]
    from app.repositories.base import utc_now_iso

    existing_reviews = [
        dict(r) for r in (item.get("reviews") or []) if r.get("user_id") != user_id
    ]
    existing_reviews.append(
        {
            "user_id": user_id,
            "user_name": user_name.strip() or "Customer",
            "rating": stars,
            "comment": clean_comment,
            "created_at": utc_now_iso(),
        }
    )
    review_count = len(existing_reviews)
    avg_rating = round(
        sum(float(r.get("rating", 0)) for r in existing_reviews) / review_count, 1
    )
    updated = food_repo.update_food_item(
        item_id,
        {
            "reviews": existing_reviews,
            "review_count": review_count,
            "rating": avg_rating,
        },
    )
    if updated is None:
        raise ValueError("Dish not found.")
    return updated

