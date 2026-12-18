"""Zomato-style live delivery tracking, route simulation, partner assignment, and ETA calculations."""

from __future__ import annotations

import hashlib
import math
from typing import Any, Callable, Mapping

from app.repositories.base import RepositoryContainer, utc_now_iso
from app.services.audit_service import record_audit_event
from app.utils.validators import FULFILLMENT_WORKFLOW, SNS_NOTIFICATION_STATUSES

DEMO_DELIVERY_PARTNERS: tuple[dict[str, Any], ...] = (
    {
        "partner_id": "DP-DEMO-101",
        "name": "Aarav Mehta",
        "phone": "+1 555-0191 (Demo)",
        "vehicle_type": "Electric Scooter",
        "vehicle_number": "DEMO-EV-4821",
        "rating": 4.9,
        "deliveries_completed": 1420,
        "avatar_url": "/static/img/delivery-partner.svg",
        "is_demo": True,
        "badge": "Simulated Demo Partner",
    },
    {
        "partner_id": "DP-DEMO-102",
        "name": "Elena Alvarez",
        "phone": "+1 555-0192 (Demo)",
        "vehicle_type": "City Motorcycle",
        "vehicle_number": "DEMO-MC-7310",
        "rating": 4.8,
        "deliveries_completed": 980,
        "avatar_url": "/static/img/delivery-partner.svg",
        "is_demo": True,
        "badge": "Simulated Demo Partner",
    },
    {
        "partner_id": "DP-DEMO-103",
        "name": "Marcus Chen",
        "phone": "+1 555-0193 (Demo)",
        "vehicle_type": "Cargo E-Bike",
        "vehicle_number": "DEMO-EB-2049",
        "rating": 4.9,
        "deliveries_completed": 1165,
        "avatar_url": "/static/img/delivery-partner.svg",
        "is_demo": True,
        "badge": "Simulated Demo Partner",
    },
    {
        "partner_id": "DP-DEMO-104",
        "name": "Priya Nair",
        "phone": "+1 555-0194 (Demo)",
        "vehicle_type": "Electric Scooter",
        "vehicle_number": "DEMO-EV-9156",
        "rating": 4.8,
        "deliveries_completed": 840,
        "avatar_url": "/static/img/delivery-partner.svg",
        "is_demo": True,
        "badge": "Simulated Demo Partner",
    },
)

# Real Manhattan street coordinates matching seeded restaurants so OSM tiles show clear city streets
_RESTAURANT_COORDS_BY_NAME: dict[str, tuple[float, float]] = {
    "Forno & Basil": (40.7248, -73.9964),
    "Iron Grill Smashhouse": (40.7465, -73.9882),
    "Saffron & Tandoor": (40.7336, -74.0027),
    "Sakura Street Kitchen": (40.7282, -73.9815),
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in kilometers between two WGS84 coordinates."""
    radius = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * (math.sin(dlon / 2) ** 2)
    )
    return 2 * radius * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _hash_ratio(seed_text: str, index: int) -> float:
    digest = hashlib.sha256(f"{seed_text}:{index}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "big")
    return val / float(0xFFFFFFFF)


def resolve_restaurant_coords(restaurant: dict[str, Any] | None, order: dict[str, Any]) -> list[float]:
    """Return stable [lat, lng] coordinates for the order's restaurant."""
    name = (restaurant or {}).get("name") or order.get("restaurant_name", "")
    if name in _RESTAURANT_COORDS_BY_NAME:
        lat, lng = _RESTAURANT_COORDS_BY_NAME[name]
        return [lat, lng]
    seed = str(order.get("restaurant_id") or name or "savorya")
    lat = round(40.7210 + _hash_ratio(seed, 0) * 0.024, 6)
    lng = round(-74.0040 + _hash_ratio(seed, 1) * 0.024, 6)
    return [lat, lng]


def derive_customer_coords(
    restaurant_coords: list[float], delivery_address: str, order_id: str
) -> list[float]:
    """Deterministically map a customer delivery address within realistic ~1.6-3.4 km range."""
    seed = f"{delivery_address.strip().lower()}::{order_id[:8]}"
    angle = _hash_ratio(seed, 2) * (2 * math.pi)
    distance_deg = 0.014 + _hash_ratio(seed, 3) * 0.015  # ~1.6 km to ~3.4 km
    dlat = math.sin(angle) * distance_deg
    dlng = math.cos(angle) * (distance_deg * 1.25)
    # Clamp nicely within walkable Manhattan/Brooklyn street bounds
    lat = round(max(40.7060, min(40.7680, restaurant_coords[0] + dlat)), 6)
    lng = round(max(-74.0140, min(-73.9620, restaurant_coords[1] + dlng)), 6)
    if abs(lat - restaurant_coords[0]) < 0.004 and abs(lng - restaurant_coords[1]) < 0.004:
        lat = round(lat + 0.012, 6)
        lng = round(lng + 0.009, 6)
    return [lat, lng]


def build_street_route(
    start_coords: list[float], end_coords: list[float], segments: int = 20
) -> list[list[float]]:
    """Build a multi-turn street-grid polyline of interpolated waypoints between start and end."""
    lat1, lng1 = float(start_coords[0]), float(start_coords[1])
    lat2, lng2 = float(end_coords[0]), float(end_coords[1])
    # Two intermediate Manhattan turns so the delivery route bends realistically along blocks
    turn_1 = [round(lat1 + (lat2 - lat1) * 0.45, 6), round(lng1 + (lng2 - lng1) * 0.12, 6)]
    turn_2 = [round(lat1 + (lat2 - lat1) * 0.55, 6), round(lng1 + (lng2 - lng1) * 0.85, 6)]
    anchors = [[lat1, lng1], turn_1, turn_2, [lat2, lng2]]

    # Sample evenly along cumulative piecewise segments
    cum_len = [0.0]
    for i in range(len(anchors) - 1):
        seg = haversine_km(anchors[i][0], anchors[i][1], anchors[i + 1][0], anchors[i + 1][1])
        cum_len.append(cum_len[-1] + max(0.01, seg))
    total = cum_len[-1]

    points: list[list[float]] = []
    for step in range(segments + 1):
        target = (step / float(segments)) * total
        seg_idx = 0
        while seg_idx < len(anchors) - 2 and cum_len[seg_idx + 1] < target:
            seg_idx += 1
        seg_start = cum_len[seg_idx]
        seg_span = max(1e-6, cum_len[seg_idx + 1] - seg_start)
        frac = min(1.0, max(0.0, (target - seg_start) / seg_span))
        p_lat = anchors[seg_idx][0] + (anchors[seg_idx + 1][0] - anchors[seg_idx][0]) * frac
        p_lng = anchors[seg_idx][1] + (anchors[seg_idx + 1][1] - anchors[seg_idx][1]) * frac
        points.append([round(p_lat, 6), round(p_lng, 6)])
    return points


def _polyline_distance_km(points: list[list[float]]) -> float:
    if len(points) < 2:
        return 0.0
    total = 0.0
    for i in range(len(points) - 1):
        total += haversine_km(points[i][0], points[i][1], points[i + 1][0], points[i + 1][1])
    return round(total, 2)


def _compute_eta_and_remaining(
    tracking: dict[str, Any],
    status: str,
    restaurant: dict[str, Any] | None = None,
) -> tuple[float, int]:
    points = tracking.get("route_points") or []
    if not points:
        return 0.0, 0
    total_km = float(tracking.get("distance_total_km") or _polyline_distance_km(points))
    cust = tracking.get("customer_coords") or points[-1]
    curr = tracking.get("current_coords") or points[0]
    idx = int(tracking.get("route_index", 0))

    if status == "Delivered":
        return 0.0, 0
    if status in {"Cancelled", "Payment Failed", "Pending Payment", "Refund Pending", "Refunded"}:
        return round(total_km, 2), 0

    if status in {"Picked Up", "Out for Delivery"}:
        # Remaining distance follows remaining route segments from current location
        rem = haversine_km(curr[0], curr[1], cust[0], cust[1])
        if 0 <= idx < len(points) - 1:
            tail = [curr] + points[idx + 1 :]
            rem = _polyline_distance_km(tail)
        rem = round(max(0.05, rem), 2) if idx < len(points) - 1 else 0.05
        # Urban courier speed ~20 km/h => ~3 min/km
        eta = max(1, int(math.ceil(rem * 3.5)))
        return rem, eta

    # Pre-pickup statuses include remaining kitchen buffer + transit time
    base_prep = int((restaurant or {}).get("delivery_time_mins", 24))
    stage_prep = {
        "Placed": base_prep,
        "Pending": base_prep,
        "Confirmed": max(14, base_prep - 3),
        "Preparing": max(10, base_prep - 7),
        "Ready for Pickup": max(6, int(math.ceil(total_km * 3.5)) + 3),
        "Partner Assigned": max(5, int(math.ceil(total_km * 3.5)) + 2),
    }
    return round(total_km, 2), stage_prep.get(status, base_prep)


def build_initial_tracking_data(
    order: dict[str, Any], restaurant: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Create deterministic initial restaurant/customer coordinates, route polyline, and ETA."""
    rest_coords = resolve_restaurant_coords(restaurant, order)
    cust_coords = derive_customer_coords(
        rest_coords, order.get("delivery_address", ""), order["order_id"]
    )
    route_points = build_street_route(rest_coords, cust_coords, segments=20)
    total_km = _polyline_distance_km(route_points)
    now = utc_now_iso()
    status = order.get("status", "Placed")

    route_idx = 0
    current_coords = list(route_points[0])
    simulation_active = False
    if status == "Out for Delivery":
        route_idx = max(4, len(route_points) // 3)
        current_coords = list(route_points[route_idx])
        simulation_active = True
    elif status == "Picked Up":
        simulation_active = True
    elif status == "Delivered":
        route_idx = len(route_points) - 1
        current_coords = list(route_points[-1])

    tracking: dict[str, Any] = {
        "restaurant_coords": rest_coords,
        "customer_coords": cust_coords,
        "route_points": route_points,
        "route_index": route_idx,
        "current_coords": current_coords,
        "distance_total_km": total_km,
        "distance_remaining_km": total_km,
        "eta_minutes": 0,
        "progress_pct": round((route_idx / max(1, len(route_points) - 1)) * 100.0, 1),
        "simulation_active": simulation_active,
        "simulation_started_at": now if simulation_active else "",
        "is_simulated": True,
        "last_updated_at": now,
    }
    rem_km, eta_mins = _compute_eta_and_remaining(tracking, status, restaurant)
    tracking["distance_remaining_km"] = rem_km
    tracking["eta_minutes"] = eta_mins
    return tracking


def ensure_order_tracking_data(
    repos: RepositoryContainer,
    order: dict[str, Any],
    restaurant: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Ensure tracking_data exists on an order record cleanly without altering workflow state."""
    existing = dict(order.get("tracking_data") or {})
    if existing.get("route_points") and existing.get("customer_coords") and existing.get("restaurant_coords"):
        return existing

    if restaurant is None and order.get("restaurant_id"):
        restaurant = repos.restaurants.get_restaurant_by_id(order["restaurant_id"])
    tracking = build_initial_tracking_data(order, restaurant)
    updates: dict[str, Any] = {"tracking_data": tracking}

    partner = dict(order.get("delivery_partner") or {})
    if order.get("status") in {"Partner Assigned", "Picked Up", "Out for Delivery", "Delivered"} and not partner.get("partner_id"):
        partner = _select_demo_partner(order["order_id"], "")
        updates["delivery_partner"] = partner

    repos.orders.update_order_fields(order["order_id"], updates)
    order["tracking_data"] = tracking
    if partner:
        order["delivery_partner"] = partner
    return tracking


def _select_demo_partner(order_id: str, partner_id: str = "") -> dict[str, Any]:
    now = utc_now_iso()
    clean_id = (partner_id or "").strip()
    if clean_id:
        for p in DEMO_DELIVERY_PARTNERS:
            if p["partner_id"] == clean_id:
                chosen = dict(p)
                chosen["assigned_at"] = now
                return chosen
        raise ValueError(f"Delivery partner '{clean_id}' was not found in demo roster.")

    idx = int(_hash_ratio(order_id, 7) * len(DEMO_DELIVERY_PARTNERS)) % len(DEMO_DELIVERY_PARTNERS)
    chosen = dict(DEMO_DELIVERY_PARTNERS[idx])
    chosen["assigned_at"] = now
    return chosen


def assign_demo_delivery_partner(
    repos: RepositoryContainer,
    config: Mapping[str, Any],
    order_id: str,
    *,
    partner_id: str = "",
    actor: dict[str, Any],
    notifier: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
    ip_address: str = "",
) -> dict[str, Any]:
    """Assign a simulated demo delivery partner and prevent duplicate partner assignments."""
    order = repos.orders.get_order_by_id(order_id)
    if order is None:
        raise ValueError("Order not found.")

    if order.get("status") in {"Delivered", "Cancelled", "Refunded", "Pending Payment", "Payment Failed"}:
        raise ValueError(f"Cannot assign a delivery partner while order is '{order['status']}'.")

    existing_partner = dict(order.get("delivery_partner") or {})
    if existing_partner.get("partner_id"):
        raise ValueError(
            f"Delivery partner {existing_partner.get('name', existing_partner['partner_id'])} is already assigned to this order."
        )

    restaurant = repos.restaurants.get_restaurant_by_id(order["restaurant_id"])
    tracking = ensure_order_tracking_data(repos, order, restaurant)
    partner = _select_demo_partner(order_id, partner_id)
    now = utc_now_iso()

    history = list(order.get("status_history", []))
    current_status = order.get("status", "Placed")
    next_status = "Partner Assigned" if current_status == "Ready for Pickup" else current_status

    history.append(
        {
            "status": next_status,
            "timestamp": now,
            "note": f"Demo delivery partner {partner['name']} ({partner['vehicle_type']} · {partner['vehicle_number']}) assigned.",
            "actor_id": actor.get("user_id", ""),
            "actor_name": actor.get("full_name", "Dispatcher"),
            "actor_role": actor.get("role", "admin"),
        }
    )

    tracking["last_updated_at"] = now
    rem_km, eta_mins = _compute_eta_and_remaining(tracking, next_status, restaurant)
    tracking["distance_remaining_km"] = rem_km
    tracking["eta_minutes"] = eta_mins

    notif_log = list(order.get("notification_log", []))
    if notifier is not None and next_status in SNS_NOTIFICATION_STATUSES:
        temp_order = {**order, "status": next_status}
        notif_log.append(notifier(temp_order, next_status))

    updated = repos.orders.update_order_fields(
        order_id,
        {
            "status": next_status,
            "delivery_partner": partner,
            "tracking_data": tracking,
            "status_history": history,
            "notification_log": notif_log,
            "updated_at": now,
        },
    )

    record_audit_event(
        repos.audit_logs,
        actor=actor,
        action="ASSIGN_DELIVERY_PARTNER",
        target_type="order",
        target_id=order_id,
        details={
            "partner_id": partner["partner_id"],
            "partner_name": partner["name"],
            "vehicle_number": partner["vehicle_number"],
            "status": next_status,
        },
        ip_address=ip_address,
    )
    return updated  # type: ignore[return-value]


def sync_tracking_with_status(
    repos: RepositoryContainer,
    order: dict[str, Any],
    new_status: str,
    restaurant: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Synchronize persisted route position, ETA, and simulation flags on status change."""
    if restaurant is None and order.get("restaurant_id"):
        restaurant = repos.restaurants.get_restaurant_by_id(order["restaurant_id"])

    tracking = ensure_order_tracking_data(repos, order, restaurant)
    points = tracking.get("route_points") or []
    last_idx = max(0, len(points) - 1)
    now = utc_now_iso()

    partner = dict(order.get("delivery_partner") or {})
    updates: dict[str, Any] = {}

    if new_status in {"Partner Assigned", "Picked Up", "Out for Delivery", "Delivered"} and not partner.get("partner_id"):
        partner = _select_demo_partner(order["order_id"], "")
        updates["delivery_partner"] = partner

    if new_status == "Picked Up":
        idx = int(tracking.get("route_index", 0))
        idx = min(last_idx, max(0, idx))
        tracking["route_index"] = idx
        tracking["current_coords"] = list(points[idx]) if points else tracking.get("current_coords")
        tracking["simulation_active"] = True
        if not tracking.get("simulation_started_at"):
            tracking["simulation_started_at"] = now
    elif new_status == "Out for Delivery":
        idx = int(tracking.get("route_index", 0))
        min_out_idx = min(last_idx, max(2, len(points) // 4)) if points else 0
        idx = max(idx, min_out_idx)
        idx = min(last_idx, idx)
        tracking["route_index"] = idx
        tracking["current_coords"] = list(points[idx]) if points else tracking.get("current_coords")
        tracking["simulation_active"] = True
        if not tracking.get("simulation_started_at"):
            tracking["simulation_started_at"] = now
    elif new_status == "Delivered":
        tracking["route_index"] = last_idx
        tracking["current_coords"] = list(points[-1]) if points else tracking.get("current_coords")
        tracking["simulation_active"] = False
    elif new_status in {"Cancelled", "Refund Pending", "Refunded"}:
        tracking["simulation_active"] = False

    tracking["progress_pct"] = round(
        (int(tracking.get("route_index", 0)) / float(max(1, last_idx))) * 100.0, 1
    )
    rem_km, eta_mins = _compute_eta_and_remaining(tracking, new_status, restaurant)
    tracking["distance_remaining_km"] = rem_km
    tracking["eta_minutes"] = eta_mins
    tracking["last_updated_at"] = now
    updates["tracking_data"] = tracking

    updated = repos.orders.update_order_fields(order["order_id"], updates)
    return updated or order


def advance_simulated_delivery_location(
    repos: RepositoryContainer,
    config: Mapping[str, Any],
    order_id: str,
    *,
    steps_ahead: int = 1,
    notifier: Callable[[dict[str, Any], str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Advance the demo delivery partner along route_points and persist progress in DB."""
    order = repos.orders.get_order_by_id(order_id)
    if order is None:
        raise ValueError("Order not found.")

    status = order.get("status", "")
    if status not in {"Picked Up", "Out for Delivery"}:
        return order

    restaurant = repos.restaurants.get_restaurant_by_id(order["restaurant_id"])
    tracking = ensure_order_tracking_data(repos, order, restaurant)
    points = tracking.get("route_points") or []
    if not points:
        return order

    last_idx = len(points) - 1
    curr_idx = int(tracking.get("route_index", 0))
    next_idx = min(last_idx, curr_idx + max(1, int(steps_ahead)))
    now = utc_now_iso()

    tracking["route_index"] = next_idx
    tracking["current_coords"] = list(points[next_idx])
    tracking["progress_pct"] = round((next_idx / float(max(1, last_idx))) * 100.0, 1)
    tracking["simulation_active"] = next_idx < last_idx
    tracking["is_simulated"] = True
    tracking["last_updated_at"] = now

    updates: dict[str, Any] = {"tracking_data": tracking}
    effective_status = status

    # Automatically transition from Picked Up -> Out for Delivery once rider leaves restaurant area
    if status == "Picked Up" and next_idx >= max(2, len(points) // 5):
        effective_status = "Out for Delivery"
        history = list(order.get("status_history", []))
        partner_name = (order.get("delivery_partner") or {}).get("name", "Delivery Partner")
        history.append(
            {
                "status": "Out for Delivery",
                "timestamp": now,
                "note": f"{partner_name} is en route to your delivery address (Simulated GPS).",
                "actor_id": "system-tracker",
                "actor_name": partner_name,
                "actor_role": "courier_sim",
            }
        )
        notif_log = list(order.get("notification_log", []))
        if notifier is not None and "Out for Delivery" in SNS_NOTIFICATION_STATUSES:
            notif_log.append(notifier({**order, "status": "Out for Delivery"}, "Out for Delivery"))
        updates["status"] = "Out for Delivery"
        updates["status_history"] = history
        updates["notification_log"] = notif_log
        updates["updated_at"] = now

    rem_km, eta_mins = _compute_eta_and_remaining(tracking, effective_status, restaurant)
    tracking["distance_remaining_km"] = rem_km
    tracking["eta_minutes"] = eta_mins
    updated = repos.orders.update_order_fields(order_id, updates)
    return updated or order


def update_delivery_location_manual(
    repos: RepositoryContainer,
    order_id: str,
    *,
    lat: float,
    lng: float,
    actor: dict[str, Any],
    ip_address: str = "",
) -> dict[str, Any]:
    """Allow authorized admin/employee to update explicit delivery partner coordinates."""
    if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lng <= 180.0):
        raise ValueError("Coordinates out of valid latitude/longitude range.")

    order = repos.orders.get_order_by_id(order_id)
    if order is None:
        raise ValueError("Order not found.")
    if order.get("status") in {"Delivered", "Cancelled", "Refunded"}:
        raise ValueError(f"Cannot update coordinates for order in '{order['status']}' status.")

    restaurant = repos.restaurants.get_restaurant_by_id(order["restaurant_id"])
    tracking = ensure_order_tracking_data(repos, order, restaurant)
    now = utc_now_iso()

    tracking["current_coords"] = [round(lat, 6), round(lng, 6)]
    cust = tracking["customer_coords"]
    rem = round(max(0.05, haversine_km(lat, lng, cust[0], cust[1])), 2)
    total = max(0.1, float(tracking.get("distance_total_km") or rem))
    tracking["distance_remaining_km"] = rem
    tracking["eta_minutes"] = max(1, int(math.ceil(rem * 3.5)))
    tracking["progress_pct"] = round(min(99.0, max(0.0, (1.0 - (rem / total)) * 100.0)), 1)
    tracking["last_updated_at"] = now

    updated = repos.orders.update_order_fields(
        order_id, {"tracking_data": tracking, "updated_at": now}
    )
    record_audit_event(
        repos.audit_logs,
        actor=actor,
        action="UPDATE_DELIVERY_COORDS",
        target_type="order",
        target_id=order_id,
        details={"lat": round(lat, 6), "lng": round(lng, 6)},
        ip_address=ip_address,
    )
    return updated or order


def get_tracking_payload(repos: RepositoryContainer, order: dict[str, Any]) -> dict[str, Any]:
    """Build unified Zomato-style tracking API response for customer/admin UI."""
    restaurant = repos.restaurants.get_restaurant_by_id(order["restaurant_id"])
    tracking = ensure_order_tracking_data(repos, order, restaurant)
    partner = dict(order.get("delivery_partner") or {})
    status = order.get("status", "Placed")
    effective_status = "Placed" if status == "Pending" else status
    step_index = (
        FULFILLMENT_WORKFLOW.index(effective_status)
        if effective_status in FULFILLMENT_WORKFLOW
        else -1
    )

    return {
        "order_id": order["order_id"],
        "status": status,
        "payment_status": order.get("payment_status", "Pending"),
        "payment_method": order.get("payment_method", ""),
        "updated_at": order.get("updated_at", ""),
        "last_updated_at": tracking.get("last_updated_at") or order.get("updated_at", ""),
        "steps": list(FULFILLMENT_WORKFLOW),
        "current_step_index": step_index,
        "status_history": list(order.get("status_history") or []),
        "restaurant": {
            "restaurant_id": order.get("restaurant_id", ""),
            "name": order.get("restaurant_name", ""),
            "address": (restaurant or {}).get("address", ""),
            "phone": (restaurant or {}).get("phone", ""),
            "coords": tracking.get("restaurant_coords"),
        },
        "customer": {
            "name": order.get("customer_name", ""),
            "phone": order.get("customer_phone", ""),
            "delivery_address": order.get("delivery_address", ""),
            "coords": tracking.get("customer_coords"),
        },
        "delivery_partner": partner if partner.get("partner_id") else None,
        "route": {
            "points": tracking.get("route_points", []),
            "current_coords": tracking.get("current_coords"),
            "route_index": int(tracking.get("route_index", 0)),
            "progress_pct": float(tracking.get("progress_pct", 0.0)),
            "distance_total_km": float(tracking.get("distance_total_km", 0.0)),
            "distance_remaining_km": float(tracking.get("distance_remaining_km", 0.0)),
            "eta_minutes": int(tracking.get("eta_minutes", 0)),
            "is_simulated": bool(tracking.get("is_simulated", True)),
            "simulation_active": bool(tracking.get("simulation_active", False)),
            "simulation_label": "Simulated Demo GPS Tracking",
        },
    }
