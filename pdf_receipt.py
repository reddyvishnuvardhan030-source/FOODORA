"""Pure-Python PDF 1.4 invoice & receipt generator (no fragile C dependencies)."""

from __future__ import annotations

import zlib
from typing import Any


def _pdf_escape(text: str) -> str:
    """Escape PDF literal string delimiters and coerce non-Latin1 chars cleanly."""
    ascii_text = text.encode("latin-1", errors="replace").decode("latin-1")
    return ascii_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _draw_text(
    ops: list[str],
    x: float,
    y: float,
    text: str,
    *,
    font: str = "F1",
    size: int = 10,
    color: tuple[float, float, float] = (0.06, 0.09, 0.16),
) -> None:
    r, g, b = color
    ops.append(f"{r:.3f} {g:.3f} {b:.3f} rg BT /{font} {size} Tf 1 0 0 1 {x:.2f} {y:.2f} Tm ({_pdf_escape(text)}) Tj ET")


def _draw_rect(
    ops: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    fill: tuple[float, float, float],
) -> None:
    r, g, b = fill
    ops.append(f"{r:.3f} {g:.3f} {b:.3f} rg {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f")


def _draw_line(
    ops: list[str],
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    color: tuple[float, float, float] = (0.85, 0.88, 0.92),
    width: float = 0.8,
) -> None:
    r, g, b = color
    ops.append(f"{width:.2f} w {r:.3f} {g:.3f} {b:.3f} RG {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S")


def _wrap_text(text: str, max_chars: int = 58) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        if len(current) + 1 + len(word) <= max_chars:
            current += f" {word}"
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def generate_order_receipt_pdf(
    order: dict[str, Any],
    payment: dict[str, Any] | None,
    restaurant: dict[str, Any] | None,
) -> bytes:
    """Build a crisp, single- or multi-section Letter-sized PDF receipt for an order."""
    # US Letter: 612 x 792 pt
    ops: list[str] = []

    # Header banner (brand dark slate + coral accent stripe)
    _draw_rect(ops, 0, 706, 612, 86, fill=(0.06, 0.09, 0.16))
    _draw_rect(ops, 0, 702, 612, 4, fill=(0.92, 0.35, 0.05))

    # Brand mark badge ("S")
    _draw_rect(ops, 44, 728, 34, 34, fill=(0.92, 0.35, 0.05))
    _draw_text(ops, 55, 738, "S", font="F2", size=18, color=(1.0, 1.0, 1.0))

    rest_name = (restaurant or {}).get("name") or order.get("restaurant_name", "Savorya Partner Kitchen")
    rest_address = (restaurant or {}).get("address") or "Verified Savorya Partner Kitchen"
    rest_phone = (restaurant or {}).get("phone") or "Support: Savorya Order Desk"

    _draw_text(ops, 90, 748, "SAVORYA OFFICIAL RECEIPT", font="F2", size=16, color=(1.0, 1.0, 1.0))
    _draw_text(ops, 90, 731, rest_name, font="F1", size=11, color=(0.98, 0.75, 0.56))

    receipt_no = (
        (payment or {}).get("receipt_number")
        or order.get("receipt_number")
        or f"RCP-{str(order.get('order_id', ''))[:8].upper()}"
    )
    tx_ref = (
        (payment or {}).get("gateway_tx_ref")
        or (payment or {}).get("payment_id")
        or order.get("transaction_id")
        or "COD-ON-DELIVERY"
    )
    pay_status = (payment or {}).get("status") or order.get("payment_status", "Pending")
    pay_time = (payment or {}).get("verified_at") or (payment or {}).get("created_at") or order.get("created_at", "")
    pay_currency = str((payment or {}).get("currency") or order.get("currency") or "USD").strip().upper()
    amt_prefix = "$" if pay_currency == "USD" else f"{pay_currency} "
    gateway_provider = str((payment or {}).get("gateway_provider", "") or "").strip().lower()
    gateway_mode = str((payment or {}).get("gateway_mode", "") or "").strip().lower()
    if gateway_provider == "razorpay":
        gateway_label = f"Razorpay ({gateway_mode.upper() or 'TEST'} - {pay_currency})"
    elif gateway_provider == "sandbox":
        gateway_label = "HMAC Sandbox (Mock Test)"
    else:
        gateway_label = "Cash on Delivery"

    _draw_text(ops, 405, 749, f"Receipt: {receipt_no}", font="F2", size=10, color=(1.0, 1.0, 1.0))
    _draw_text(
        ops,
        405,
        734,
        f"Order: #{str(order.get('order_id', ''))[:8].upper()}",
        font="F1",
        size=10,
        color=(0.82, 0.86, 0.92),
    )

    # Restaurant & Customer info grid
    y = 674.0
    _draw_text(ops, 44, y, "MERCHANT / KITCHEN", font="F2", size=9, color=(0.45, 0.52, 0.62))
    _draw_text(ops, 320, y, "DELIVER TO CUSTOMER", font="F2", size=9, color=(0.45, 0.52, 0.62))
    y -= 15
    _draw_text(ops, 44, y, rest_name, font="F2", size=11)
    _draw_text(ops, 320, y, order.get("customer_name", ""), font="F2", size=11)
    y -= 14
    _draw_text(ops, 44, y, rest_address[:44], font="F1", size=9, color=(0.30, 0.36, 0.46))
    addr_lines = _wrap_text(str(order.get("delivery_address", "")), max_chars=44)
    _draw_text(ops, 320, y, addr_lines[0], font="F1", size=9, color=(0.30, 0.36, 0.46))
    y -= 13
    _draw_text(ops, 44, y, rest_phone[:44], font="F1", size=9, color=(0.30, 0.36, 0.46))
    if len(addr_lines) > 1:
        _draw_text(ops, 320, y, addr_lines[1], font="F1", size=9, color=(0.30, 0.36, 0.46))
    else:
        _draw_text(ops, 320, y, f"Phone: {order.get('customer_phone', '')}", font="F1", size=9, color=(0.30, 0.36, 0.46))
    cust_email = (payment or {}).get("customer_email", "")
    if cust_email:
        y -= 12
        _draw_text(ops, 320, y, f"Email: {cust_email[:40]}", font="F1", size=8, color=(0.30, 0.36, 0.46))

    y -= 20
    _draw_rect(ops, 44, y - 44, 524, 52, fill=(0.97, 0.98, 0.99))
    _draw_text(ops, 56, y - 8, f"Order ID: {order.get('order_id', '')}", font="F1", size=8, color=(0.30, 0.36, 0.46))
    _draw_text(ops, 56, y - 22, f"Payment Method: {order.get('payment_method', '')}", font="F1", size=9)
    _draw_text(ops, 56, y - 36, f"Gateway: {gateway_label}", font="F1", size=8, color=(0.30, 0.36, 0.46))
    _draw_text(ops, 320, y - 8, f"Transaction Ref: {tx_ref[:34]}", font="F1", size=8, color=(0.30, 0.36, 0.46))
    _draw_text(ops, 320, y - 22, f"Payment Status: {pay_status}  |  Date: {str(pay_time)[:19].replace('T', ' ')} UTC", font="F2", size=8, color=(0.04, 0.47, 0.34) if pay_status == "Paid" else (0.15, 0.23, 0.35))

    y -= 66
    # Table Header
    _draw_rect(ops, 44, y - 4, 524, 20, fill=(0.94, 0.96, 0.98))
    _draw_text(ops, 52, y + 2, "ITEM", font="F2", size=9, color=(0.30, 0.36, 0.46))
    _draw_text(ops, 355, y + 2, "QTY", font="F2", size=9, color=(0.30, 0.36, 0.46))
    _draw_text(ops, 415, y + 2, "UNIT PRICE", font="F2", size=9, color=(0.30, 0.36, 0.46))
    _draw_text(ops, 505, y + 2, "TOTAL", font="F2", size=9, color=(0.30, 0.36, 0.46))

    y -= 20
    for item in order.get("items", []):
        if y < 170:
            break
        name = str(item.get("name", "Dish"))[:46]
        qty = int(item.get("quantity", 1))
        unit_price = float(item.get("unit_price", 0.0))
        line_total = float(item.get("line_total", 0.0))
        _draw_text(ops, 52, y, name, font="F1", size=10)
        _draw_text(ops, 360, y, str(qty), font="F1", size=10)
        _draw_text(ops, 420, y, f"{amt_prefix}{unit_price:.2f}", font="F1", size=10)
        _draw_text(ops, 505, y, f"{amt_prefix}{line_total:.2f}", font="F2", size=10)
        y -= 10
        _draw_line(ops, 44, y, 568, y)
        y -= 14

    y -= 8
    # Totals block
    summary_rows = [
        ("Subtotal", f"{amt_prefix}{float(order.get('subtotal', 0.0)):.2f}"),
        ("Discount" + (f" ({order.get('coupon_code')})" if order.get("coupon_code") else ""), f"-{amt_prefix}{float(order.get('discount_amount', 0.0)):.2f}"),
        ("Delivery Fee", "FREE" if float(order.get("delivery_fee", 0.0)) == 0 else f"{amt_prefix}{float(order.get('delivery_fee', 0.0)):.2f}"),
        ("Tax", f"{amt_prefix}{float(order.get('tax', 0.0)):.2f}"),
    ]
    for label, val in summary_rows:
        _draw_text(ops, 360, y, label, font="F1", size=10, color=(0.30, 0.36, 0.46))
        _draw_text(ops, 505, y, val, font="F1", size=10)
        y -= 16

    _draw_line(ops, 355, y + 6, 568, y + 6, color=(0.06, 0.09, 0.16), width=1.2)
    y -= 6
    final_label = "Amount Due (COD)" if pay_status == "Pending" else "Final Amount Paid"
    _draw_text(ops, 360, y, final_label, font="F2", size=12, color=(0.06, 0.09, 0.16))
    _draw_text(ops, 500, y, f"{amt_prefix}{float(order.get('total_amount', 0.0)):.2f}", font="F2", size=13, color=(0.92, 0.35, 0.05))

    if payment and payment.get("refund_status") and payment["refund_status"] != "None":
        y -= 24
        _draw_text(
            ops,
            44,
            y,
            f"Refund Status: {payment['refund_status']} (${float(payment.get('refund_amount', 0.0)):.2f}) - {payment.get('refund_reason', '')}",
            font="F2",
            size=9,
            color=(0.72, 0.11, 0.11),
        )

    # Footer
    _draw_line(ops, 44, 62, 568, 62)
    _draw_text(
        ops,
        44,
        46,
        "Thank you for ordering with Savorya. Receipt generated after server-side payment verification.",
        font="F1",
        size=8,
        color=(0.45, 0.52, 0.62),
    )

    content_stream = "\n".join(ops).encode("latin-1")
    compressed = zlib.compress(content_stream)

    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>\nendobj\n",
        (
            f"6 0 obj\n<< /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
            + compressed
            + b"\nendstream\nendobj\n"
        ),
    ]

    buffer = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(buffer))
        buffer.extend(obj)

    xref_pos = len(buffer)
    buffer.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buffer.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        buffer.extend(f"{offset:010d} 00000 n \n".encode("ascii"))

    buffer.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buffer)
