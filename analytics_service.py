"""Admin analytics computed strictly from real database records."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.repositories.base import RepositoryContainer
from app.utils.validators import ORDER_STATUSES

PENDING_PIPELINE_STATUSES = {
    "Placed",
    "Pending",
    "Confirmed",
    "Preparing",
    "Ready for Pickup",
    "Out for Delivery",
    "Pending Payment",
}
NON_REVENUE_ORDER_STATUSES = {"Cancelled", "Payment Failed", "Refunded", "Pending Payment"}


def _money(val: Decimal) -> float:
    return float(val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def compute_admin_statistics(repos: RepositoryContainer) -> dict[str, Any]:
    """Aggregate real revenue, daily/monthly sales, popular items, customer, employee & payment stats."""
    orders = repos.orders.list_all_orders()
    restaurants = repos.restaurants.list_restaurants()
    food_items = repos.food_items.list_food_items()
    users = repos.users.list_users()
    payments = repos.payments.list_all_payments()
    coupons = repos.coupons.list_coupons()

    status_counts: dict[str, int] = {status: 0 for status in ORDER_STATUSES}
    revenue_dec = Decimal("0.00")
    non_revenue_excluded_count = 0
    active_orders = 0

    restaurant_stats: dict[str, dict[str, Any]] = {}
    daily_buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"orders": 0, "revenue_dec": Decimal("0.00")}
    )
    monthly_buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"orders": 0, "revenue_dec": Decimal("0.00")}
    )
    item_popularity: dict[str, dict[str, Any]] = {}
    customer_order_counts: dict[str, int] = defaultdict(int)

    for order in orders:
        raw_status = order.get("status", "Placed")
        canonical_status = "Placed" if raw_status == "Pending" else raw_status
        status_counts[canonical_status] = status_counts.get(canonical_status, 0) + 1

        if raw_status in PENDING_PIPELINE_STATUSES:
            active_orders += 1

        if raw_status not in NON_REVENUE_ORDER_STATUSES:
            amount_dec = Decimal(str(order.get("total_amount", 0)))
            revenue_dec += amount_dec
            customer_order_counts[order["user_id"]] += 1

            rest_name = order.get("restaurant_name") or "Unknown Kitchen"
            bucket = restaurant_stats.setdefault(
                rest_name, {"name": rest_name, "orders": 0, "revenue_dec": Decimal("0.00")}
            )
            bucket["orders"] += 1
            bucket["revenue_dec"] += amount_dec

            created_iso = str(order.get("created_at", ""))
            if len(created_iso) >= 10:
                day_key = created_iso[:10]
                month_key = created_iso[:7]
                daily_buckets[day_key]["orders"] += 1
                daily_buckets[day_key]["revenue_dec"] += amount_dec
                monthly_buckets[month_key]["orders"] += 1
                monthly_buckets[month_key]["revenue_dec"] += amount_dec

            for line in order.get("items", []):
                dish_name = str(line.get("name", "Dish"))
                qty = int(line.get("quantity", 1))
                line_rev = Decimal(str(line.get("line_total", 0.0)))
                pop = item_popularity.setdefault(
                    dish_name, {"name": dish_name, "units_sold": 0, "revenue_dec": Decimal("0.00")}
                )
                pop["units_sold"] += qty
                pop["revenue_dec"] += line_rev
        else:
            non_revenue_excluded_count += 1

    paid_order_count = len(orders) - non_revenue_excluded_count
    avg_order_dec = revenue_dec / paid_order_count if paid_order_count > 0 else Decimal("0.00")

    top_restaurants = sorted(
        (
            {
                "name": entry["name"],
                "orders": entry["orders"],
                "revenue": _money(entry["revenue_dec"]),
            }
            for entry in restaurant_stats.values()
        ),
        key=lambda row: (row["revenue"], row["orders"]),
        reverse=True,
    )[:5]

    daily_sales = [
        {"date": day, "orders": vals["orders"], "revenue": _money(vals["revenue_dec"])}
        for day, vals in sorted(daily_buckets.items())[-14:]
    ]
    monthly_sales = [
        {"month": mon, "orders": vals["orders"], "revenue": _money(vals["revenue_dec"])}
        for mon, vals in sorted(monthly_buckets.items())[-12:]
    ]

    popular_items = sorted(
        (
            {
                "name": entry["name"],
                "units_sold": entry["units_sold"],
                "revenue": _money(entry["revenue_dec"]),
            }
            for entry in item_popularity.values()
        ),
        key=lambda row: (row["units_sold"], row["revenue"]),
        reverse=True,
    )[:8]

    customers = [u for u in users if u.get("role", "customer") == "customer"]
    employees = [u for u in users if u.get("role") == "employee"]
    emp_by_role: dict[str, int] = defaultdict(int)
    for emp in employees:
        emp_by_role[emp.get("employee_role") or "Unassigned"] += 1

    customer_stats = {
        "total": len(customers),
        "active": sum(1 for c in customers if c.get("is_active", True)),
        "with_orders": len(customer_order_counts),
        "repeat": sum(1 for cnt in customer_order_counts.values() if cnt >= 2),
    }
    employee_stats = {
        "total": len(employees),
        "active": sum(1 for e in employees if e.get("is_active", True)),
        "by_role": dict(emp_by_role),
    }

    paid_volume_dec = Decimal("0.00")
    refunded_volume_dec = Decimal("0.00")
    payment_method_counts: dict[str, int] = defaultdict(int)
    payment_status_counts: dict[str, int] = defaultdict(int)
    for p in payments:
        st = p.get("status", "Pending")
        payment_status_counts[st] += 1
        payment_method_counts[p.get("payment_method", "Other")] += 1
        if st == "Paid":
            paid_volume_dec += Decimal(str(p.get("amount", 0.0)))
        elif st == "Refunded":
            refunded_volume_dec += Decimal(str(p.get("refund_amount") or p.get("amount", 0.0)))

    payment_stats = {
        "total_transactions": len(payments),
        "paid_count": payment_status_counts.get("Paid", 0),
        "paid_volume": _money(paid_volume_dec),
        "pending_cod_count": payment_status_counts.get("Pending", 0),
        "failed_count": payment_status_counts.get("Failed", 0),
        "refund_pending_count": payment_status_counts.get("Refund Pending", 0),
        "refunded_count": payment_status_counts.get("Refunded", 0),
        "refunded_volume": _money(refunded_volume_dec),
        "by_method": dict(payment_method_counts),
    }

    active_restaurants = sum(1 for r in restaurants if r.get("is_active", True))

    return {
        "total_orders": len(orders),
        "active_orders": active_orders,
        "delivered_orders": status_counts.get("Delivered", 0),
        "cancelled_orders": status_counts.get("Cancelled", 0),
        "failed_payment_orders": status_counts.get("Payment Failed", 0),
        "refund_orders": status_counts.get("Refund Pending", 0) + status_counts.get("Refunded", 0),
        "total_revenue": _money(revenue_dec),
        "average_order_value": _money(avg_order_dec),
        "total_restaurants": len(restaurants),
        "active_restaurants": active_restaurants,
        "total_dishes": len(food_items),
        "active_coupons": sum(1 for c in coupons if c.get("is_active", True)),
        "total_customers": customer_stats["total"],
        "status_breakdown": status_counts,
        "top_restaurants": top_restaurants,
        "daily_sales": daily_sales,
        "monthly_sales": monthly_sales,
        "popular_items": popular_items,
        "customer_stats": customer_stats,
        "employee_stats": employee_stats,
        "payment_stats": payment_stats,
        "recent_orders": orders[:8],
    }
