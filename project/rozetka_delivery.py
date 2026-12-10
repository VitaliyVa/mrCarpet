"""ROZETKA Delivery shipments from the Telegram bot.

The seller cabinet (seller.rozetka.com.ua → Модулі → ROZETKA Delivery) calls
these Seller API endpoints with the same bearer token we already use
(read from the cabinet JS on 10.12.2026; not in the public docs, so they can
change without notice):

  GET  /delivery-rozetka/get-user-info/{order_id}  buyer, branch, limits
  POST /delivery-rozetka/create-ttn                 creates the shipment
  POST /delivery-rozetka/ttn-print-batch            {track_numbers:[...]} -> PDF

In Ланівці there is no ROZETKA shop that accepts parcels, so we hand them in
at a Meest branch (carrier 4 = «Meest Пошта» in the cabinet form). Meest
branches take sides up to 70 cm; branch №2 takes up to 10 kg, №1 up to 30 kg.
Ids come from GET cabinet-seller.rozetka.com.ua/v1/meest/find-pickups.
"""

from __future__ import annotations

import math
import re

CARRIER_OCTOPUS = 1  # ROZETKA Delivery shop
CARRIER_MEEST = 4  # Meest branch

SENDER_NAME = "Стецюк Микола Олексійович"
SENDER_PHONE = "380963988875"
SENDER_CITY = "Ланівці"
# (Meest pickup id, address, max kg); the first one that takes the weight wins.
SENDER_BRANCHES = (
    ("ce919d97-ee3f-422d-beec-ee26bb4055e1", "Ланівці вул. Незалежності, 13/1", 10.0, "№2, магазин Dевайс"),
    ("25999567-d5db-4a08-bc6c-c3b77cb27132", "Ланівці вул. Грушевського, 1 а", 30.0, "№1, магазин ТехноЛюкс"),
)
MAX_SIDE_CM = 70
MIN_SIDE_CM = 5


class DeliveryError(Exception):
    pass


def _ceil(value: float) -> int:
    return int(math.ceil(round(value, 6)))


def parcel(items: list[dict]) -> dict:
    """Weight and box for the whole order from order_items() logistics.

    One roll: length = roll length, width = height = diameter. A roll longer
    than 70 cm does not fit Meest, so the rug is folded in half first
    (roll twice as thick, half as long). Several rolls lie side by side.
    """
    if not items or any(not i.get("ship") for i in items):
        raise DeliveryError("немає розміру товару, щоб порахувати вагу і габарити")
    rolls = []
    weight = 0.0
    folded = False
    for item in items:
        ship = item["ship"]
        qty = int(item.get("quantity") or 1)
        weight += float(ship["weight_kg"]) * qty
        a, b, length = ship["package"]
        diameter = max(a, b)
        if length > MAX_SIDE_CM:
            folded = True
            length = _ceil((length - 3) / 2) + 3
            diameter = _ceil(diameter * 1.42)
        rolls += [(diameter, length)] * qty
    length = max(r[1] for r in rolls)
    height = max(r[0] for r in rolls)
    width = sum(r[0] for r in rolls)
    sides = [max(MIN_SIDE_CM, _ceil(v)) for v in (length, width, height)]
    if max(sides) > MAX_SIDE_CM:
        raise DeliveryError(
            f"посилка {sides[0]}x{sides[1]}x{sides[2]} см більша за 70 см: Meest не прийме"
        )
    weight = round(max(weight, 0.1) + 1e-9, 1)
    return {
        "weight": weight,
        "length": sides[0],
        "width": sides[1],
        "height": sides[2],
        "volume": round(sides[0] * sides[1] * sides[2] / 1_000_000, 3),
        "folded": folded,
    }


def sender_branch(weight: float) -> tuple[str, str, float, str]:
    for branch in SENDER_BRANCHES:
        if weight <= branch[2]:
            return branch
    raise DeliveryError(f"{weight} кг: більше, ніж приймає відділення Meest у Ланівцях (30 кг)")


def _phone(raw) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if digits.startswith("0") and len(digits) == 10:
        digits = "38" + digits
    return digits


def build_payload(order_id: int, info: dict, box: dict) -> dict:
    """Body for POST /delivery-rozetka/create-ttn, as the cabinet form sends it."""
    branch_id, branch_address, _, _ = sender_branch(box["weight"])
    amount = float(str(info.get("amount") or "0").replace(",", ".") or 0)
    street = ", ".join(p for p in (info.get("street"), info.get("houseNumber")) if p)
    return {
        "description": None,
        "registration_date": None,
        "return_operations": None,
        "departure_time": None,
        "params": {
            "weight": box["weight"],
            "length": box["length"],
            "width": box["width"],
            "height": box["height"],
            "volume": box["volume"],
        },
        "sender": {
            "type": "natural",
            "city": SENDER_CITY,
            "department": branch_id,
            "name": SENDER_NAME,
            "phones": [SENDER_PHONE],
            "address": branch_address,
            "info": None,
        },
        "recipient": {
            "type": "natural",
            "city": info.get("city") or "",
            "department": str(info.get("departmentId") or ""),
            "name": info.get("name") or "",
            "phones": [_phone(info.get("phone"))],
            "address": street,
            "info": None,
        },
        "has_paid": True,
        "cost": "",
        "payer": "sender",
        "is_insurance_enabled": True,
        "declared_insurance_cost": round(amount, 2) if amount else None,
        "carrier": CARRIER_MEEST,
        "places": 1,
        "order_id": int(order_id),
    }


def check_limits(info: dict, box: dict) -> None:
    """Receiver branch limits from get-user-info (None = no limit)."""
    limits = info.get("departmentRestrictions") or {}
    checks = (
        ("max_physical_weight", box["weight"], "кг"),
        ("max_weight", box["weight"], "кг"),
        ("max_length", box["length"], "см"),
        ("max_width", box["width"], "см"),
        ("max_height", box["height"], "см"),
    )
    for key, value, unit in checks:
        limit = limits.get(key)
        try:
            limit = float(limit) if limit not in (None, "") else None
        except (TypeError, ValueError):
            limit = None
        if limit and value > limit:
            raise DeliveryError(f"відділення покупця приймає до {limit:g} {unit}, а в нас {value:g} {unit}")


def _find_ttn(content) -> str:
    """Track number from the create-ttn answer, whatever its exact shape."""
    if isinstance(content, (str, int)) and re.fullmatch(r"[A-Za-z0-9-]{6,40}", str(content)):
        return str(content)
    if isinstance(content, dict):
        for key in ("ttn", "track_number", "trackNumber", "track_num", "number", "barcode"):
            value = content.get(key)
            if isinstance(value, (str, int)) and str(value).strip():
                return str(value).strip()
        for value in content.values():
            found = _find_ttn(value) if isinstance(value, (dict, list)) else ""
            if found:
                return found
    if isinstance(content, list):
        for value in content:
            found = _find_ttn(value)
            if found:
                return found
    return ""


def user_info(client, order_id: int) -> dict:
    return client.request("GET", f"/delivery-rozetka/get-user-info/{int(order_id)}") or {}


def create_ttn(client, order_id: int, payload: dict) -> str:
    content = client.request("POST", "/delivery-rozetka/create-ttn", json=payload)
    ttn = _find_ttn(content)
    if not ttn:
        order = client.get_order(int(order_id), expand="") or {}
        ttn = str(order.get("ttn") or "").strip()
    if not ttn:
        raise DeliveryError("Rozetka створила ТТН, але не повернула номер. Гляньте в кабінеті")
    return ttn


def label_pdf(client, ttn: str) -> bytes:
    return client.request_file(
        "POST", "/delivery-rozetka/ttn-print-batch", json={"track_numbers": [ttn]}
    )
