"""Day-to-day operations that need no AI: receiving deliveries, the buy list, table bookings and
customer orders. When something goes wrong (short, late, bad quality), it is saved to memory
automatically, in the words of the person who received it."""

from __future__ import annotations

import math
import random
import uuid
from datetime import date, timedelta

from . import catalog
from .analytics import carry_over, live_stock
from .db import KitchenDB
from .generator import split_hours
from .insights import Index
from .memory import MemoryEvent
from .planner import ceil_half, forecast_plates, plan_order

ORDER_FLOW = {"new": {"cooking", "cancelled"}, "cooking": {"ready", "cancelled"}, "ready": {"served"},
              "served": set(), "cancelled": set()}
RES_STATUSES = {"booked", "seated", "done", "cancelled", "no_show"}
CHANNELS = {"dine-in", "takeaway", "swiggy", "zomato"}
QUALITY = {"good", "ok", "bad"}
ROLE_TAG = {"owner": "owner", "chef": "kitchen", "worker": "stores"}
PACKS = {"rice": 25.0, "butter": 1.0, "cream": 1.0}   # staples come in packs
STAPLE_SUPPLIER = {"rice": "E", "butter": "C", "cream": "C"}


def author_of(user: dict) -> str:
    return f"{user['name']} ({ROLE_TAG.get(user['role'], user['role'])})"


def _mins(t: str) -> int:
    h, m = (int(x) for x in t.split(":"))
    return h * 60 + m


def _fmt(mins: int) -> str:
    return f"{mins // 60:02d}:{mins % 60:02d}"


# -- the demo day ------------------------------------------------------------------------

def seed_today(db: KitchenDB, events: list[MemoryEvent], today: date, now: tuple[int, int]) -> dict:
    """Monday 18 May so far: last night's stock count, this morning's deliveries, bookings,
    and the customer orders up to the demo clock."""
    rnd = random.Random(518)  # its own random stream: the 9-week history never changes
    now_m = now[0] * 60 + now[1]
    db.set_stock_count(today, catalog.DEMO_OPENING_STOCK, "Manju (kitchen)")

    plan = plan_order(db, events, today, today - timedelta(days=1))
    lines = [{"supplier": l["supplier"]["code"], "ingredient": l["ingredient"], "qty": l["recommended"],
              "price": l["supplier"]["price"]} for l in plan["lines"] if l["recommended"]]
    db.add_purchase_orders(today, lines)
    arrivals = {"D": "07:25", "A": "07:55", "B": "08:05"}  # the dairy hasn't come yet
    for po in db.purchase_orders(today):
        t = arrivals.get(po["supplier"])
        if t and _mins(t) <= now_m:
            db.receive_purchase(po["id"], po["qty"], po["qty"], t, "good", "", "Suresh (stores)")

    for offset, t, name, party, table, notes in catalog.DEMO_RESERVATIONS:
        day = today + timedelta(days=offset)
        status = "booked"
        if offset == 0 and _mins(t) + 90 <= now_m:
            status = "done"
        elif offset == 0 and _mins(t) <= now_m:
            status = "seated"
        db.add_reservation({"day": day.isoformat(), "time": t, "name": name, "phone": "", "party": party,
                            "table_no": table, "status": status, "notes": notes, "created_by": "Ravi (owner)"})

    idx = Index.build([e for e in events if e.day < today])
    fc = forecast_plates(db, idx, today, today - timedelta(days=1))["plates"]
    n_orders = 0
    slots: dict[int, list[str]] = {}
    for dish in catalog.DISHES:
        for h, n in split_hours(today, round(fc.get(dish, 0))).items():
            slots.setdefault(h, []).extend([dish] * n)
    for h in sorted(slots):
        if h * 60 >= now_m:
            break
        plates = slots[h]
        rnd.shuffle(plates)
        if h == now[0]:  # this hour is only partly over
            plates = plates[: round(len(plates) * now[1] / 60)]
        while plates:
            size = min(len(plates), rnd.choice([1, 1, 2, 2, 3, 4]))
            items: dict[str, int] = {}
            for d in plates[:size]:
                items[d] = items.get(d, 0) + 1
            plates = plates[size:]
            minute = rnd.randrange(0, 60 if h < now[0] else max(1, now[1]))
            t = h * 60 + minute
            channel = rnd.choices(["dine-in", "swiggy", "zomato", "takeaway"], [6, 2, 1.5, 0.5])[0]
            table = f"T{rnd.randint(1, 8)}" if channel == "dine-in" else ""
            age = now_m - t
            status = "served" if age > 30 else "ready" if age > 20 else "cooking" if age > 8 else "new"
            db.add_order(today, _fmt(t), channel, table, items, "", "Ravi (owner)", status)
            for d, q in items.items():
                db.add_live_sale(today, h, d, q)
            n_orders += 1
    return {"orders": n_orders, "purchase_orders": len(lines)}


# -- receiving ----------------------------------------------------------------------------

def receive(db: KitchenDB, po_id: int, billed: float, received: float, arrived: str, quality: str,
            note: str, user: dict, today: date) -> tuple[dict, list[MemoryEvent]]:
    po = db.purchase_order(po_id)
    if not po or po["day"] != today.isoformat():
        raise ValueError("No such delivery for today")
    if po["status"] == "received":
        raise ValueError("Already received")
    if quality not in QUALITY:
        raise ValueError("Quality must be good, ok or bad")
    if not (0 <= received <= 500 and 0 < billed <= 500):
        raise ValueError("Check the quantities")
    _mins(arrived)  # raises on a bad time
    who = author_of(user)
    db.receive_purchase(po_id, billed, received, arrived, quality, note.strip()[:300], who)

    s = catalog.SUPPLIERS[po["supplier"]]
    ing = catalog.INGREDIENTS[po["ingredient"]]
    unit = ing["unit"]
    out: list[MemoryEvent] = []

    def add(kind: str, text: str, summary: str, **data) -> None:
        out.append(MemoryEvent(event_id=f"{today.isoformat()}-{kind}-recv-{uuid.uuid4().hex[:6]}", day=today,
                               kind=kind, note=text, summary=summary, author=who, time=arrived,
                               data={k: str(v) for k, v in data.items()}))

    if billed - received >= 0.05:
        add("short_weight",
            f"{s['short']} ka {ing['name'].lower()} bill pe {billed:g} {unit}, tola to {received:g} {unit} nikla.",
            f"Billed {billed:g} {unit} {ing['name'].lower()} from {s['name']} but only {received:g} {unit} arrived.",
            supplier=po["supplier"], ingredient=po["ingredient"], billed_kg=f"{billed:g}", received_kg=f"{received:g}")
    late = _mins(arrived) - _mins(s["due"])
    if late >= 15:
        add("late_delivery", f"{s['short']} ka maal {arrived} pe aaya (time tha {s['due']}).",
            f"{s['name']} delivered late, at {arrived} (due {s['due']}).",
            supplier=po["supplier"], ingredient=po["ingredient"], arrived=arrived, due=s["due"], minutes_late=late)
    if quality == "bad":
        add("quality", note.strip() or f"{s['short']} ka {ing['name'].lower()} quality theek nahi tha.",
            f"Quality problem: {s['name']}'s {ing['name'].lower()} was not good." + (f" ({note.strip()})" if note.strip() else ""),
            supplier=po["supplier"], ingredient=po["ingredient"])
    return dict(db.purchase_order(po_id)), out


def deliveries_today(db: KitchenDB, events: list[MemoryEvent], today: date, money: bool) -> dict:
    plan = plan_order(db, events, today, today - timedelta(days=1))
    warn = {l["ingredient"]: l["warnings"] for l in plan["lines"]}
    rows = []
    for po in db.purchase_orders(today):
        s = catalog.SUPPLIERS[po["supplier"]]
        late_now = po["status"] == "pending"
        row = {**{k: po[k] for k in po.keys()}, "supplier_name": s["name"], "due": s["due"],
               "ingredient_name": catalog.INGREDIENTS[po["ingredient"]]["name"],
               "unit": catalog.INGREDIENTS[po["ingredient"]]["unit"],
               "checks": [w["text"] for w in warn.get(po["ingredient"], []) if w["kind"] in ("short", "quality")
                          and (w["kind"] != "quality" or s["short"] in w["text"])],
               "pending": late_now}
        if not money:
            row.pop("price", None)
        rows.append(row)
    return {"day": today.isoformat(), "label": catalog.fmt_day(today), "rows": rows}


# -- tomorrow's buy list (the automatic restock order) --------------------------------------

def buy_list(db: KitchenDB, events: list[MemoryEvent], idx: Index, today: date, now: tuple[int, int],
             placed_by: str | None = None) -> dict:
    target = today + timedelta(days=1)
    plan = plan_order(db, events, target, today)
    stock = live_stock(db, idx, today, now)
    lines = []
    for l in plan["lines"]:
        carry = carry_over(stock, l["ingredient"])
        qty = ceil_half(max(0.0, l["recommended"] - carry)) if carry else l["recommended"]
        lines.append({
            "ingredient": l["ingredient"], "name": l["name"], "unit": l["unit"], "need": l["recommended"],
            "in_stock": round(carry, 1), "qty": qty, "supplier": l["supplier"]["code"],
            "supplier_name": l["supplier"]["name"], "price": l["supplier"]["price"],
            "cost": round(qty * l["supplier"]["price"]),
            "why": [r["text"] for r in l["reasons"] if r.get("kind") in ("rule", "late", "cost", "stockout", "event")][:2],
            "checks": [w["text"] for w in l["warnings"]][:2],
        })
    # Staples (rice, butter, cream): reorder when less than 3 days are left, enough for a week.
    for row in stock["rows"]:
        ing = row["ingredient"]
        daily = row["daily_need"]
        if ing not in STAPLE_SUPPLIER or not daily:
            continue
        cover = max(row["left"], 0) / daily
        if cover >= 3:
            continue
        days = min(7, catalog.KEEPS_DAYS[ing] - 1)
        pack = PACKS[ing]
        qty = max(pack, math.ceil(max(0.0, daily * days - max(row["left"], 0)) / pack) * pack)
        code = STAPLE_SUPPLIER[ing]
        price = db.latest_price(code, ing, today)
        lines.append({
            "ingredient": ing, "name": row["name"], "unit": row["unit"], "need": round(daily * days, 1),
            "in_stock": round(max(row["left"], 0), 1), "qty": qty, "supplier": code,
            "supplier_name": catalog.SUPPLIERS[code]["name"], "price": price, "cost": round(qty * price),
            "why": [f"Only about {cover:.1f} days left at {daily:.1f} {row['unit']} a day. This covers {days} days."],
            "checks": [],
        })
    groups = {}
    for l in lines:
        if l["qty"] <= 0:
            continue
        groups.setdefault(l["supplier"], []).append(l)
    messages = []
    for code, items in groups.items():
        s = catalog.SUPPLIERS[code]
        body = ", ".join(f"{i['name']} {i['qty']:g} {i['unit']}" for i in items)
        messages.append({
            "supplier": code, "supplier_name": s["name"],
            "text": (f"Namaste {s['short']} ji, order for {catalog.fmt_day(target)} from "
                     f"{catalog.RESTAURANT['name']}: {body}. Please deliver by {s['due']}. Thank you!"),
        })
    placed = db.purchase_orders(target)
    return {"target": target.isoformat(), "target_label": catalog.fmt_day(target), "lines": lines,
            "messages": messages, "total": sum(l["cost"] for l in lines if l["qty"] > 0),
            "placed": bool(placed), "event": plan["event"]["label"] if plan["event"] else None}


def place_orders(db: KitchenDB, buy: dict) -> int:
    lines = [{"supplier": l["supplier"], "ingredient": l["ingredient"], "qty": l["qty"], "price": l["price"]}
             for l in buy["lines"] if l["qty"] > 0]
    db.add_purchase_orders(date.fromisoformat(buy["target"]), lines)
    return len(lines)


# -- reservations ----------------------------------------------------------------------------

def check_reservation(r: dict, today: date) -> dict:
    name = str(r.get("name", "")).strip()
    if not name:
        raise ValueError("Name is needed")
    day = date.fromisoformat(str(r.get("day")))
    if day < today:
        raise ValueError("That date has passed")
    t = str(r.get("time", ""))
    if not (11 * 60 <= _mins(t) <= 23 * 60):
        raise ValueError("We take bookings from 11:00 to 23:00")
    party = int(r.get("party", 0))
    if not 1 <= party <= catalog.RESTAURANT["seats"]:
        raise ValueError("Party size must be between 1 and the number of seats")
    return {"day": day.isoformat(), "time": t, "name": name[:60], "phone": str(r.get("phone", ""))[:20],
            "party": party, "table_no": str(r.get("table_no", ""))[:20], "notes": str(r.get("notes", ""))[:200]}


def reservations_view(db: KitchenDB, start: date, days: int, show_contact: bool) -> dict:
    rows = []
    for r in db.reservations(start, start + timedelta(days=days - 1)):
        row = dict(r)
        if not show_contact:
            row.pop("phone", None)
            row["name"] = row["name"].split(" ")[0]
        rows.append(row)
    by_day = {}
    for r in rows:
        if r["status"] in ("booked", "seated"):
            by_day[r["day"]] = by_day.get(r["day"], 0) + r["party"]
    return {"from": start.isoformat(), "rows": rows, "covers_by_day": by_day,
            "seats": catalog.RESTAURANT["seats"]}


# -- customer orders ---------------------------------------------------------------------------

def check_order(body: dict) -> tuple[str, str, dict[str, int], str]:
    channel = str(body.get("channel", "dine-in"))
    if channel not in CHANNELS:
        raise ValueError("Unknown channel")
    items = {}
    for dish, q in (body.get("items") or {}).items():
        if dish not in catalog.DISHES:
            raise ValueError(f"Unknown dish {dish}")
        q = int(q)
        if not 0 <= q <= 50:
            raise ValueError("Quantity must be 0 to 50")
        if q:
            items[dish] = q
    if not items:
        raise ValueError("Add at least one dish")
    table = str(body.get("table_no", ""))[:10] if channel == "dine-in" else ""
    return channel, table, items, str(body.get("note", ""))[:200]


def order_total(items: dict[str, int]) -> int:
    return sum(catalog.DISHES[d]["price"] * q for d, q in items.items())


def orders_view(db: KitchenDB, today: date, money: bool) -> dict:
    rows = db.orders(today)
    out = []
    for o in rows:
        row = {**o, "lines": [{"dish": d, "name": catalog.DISHES[d]["name"], "qty": q} for d, q in o["items"].items()]}
        if money:
            row["total"] = order_total(o["items"])
        out.append(row)
    counts = {s: sum(1 for o in rows if o["status"] == s) for s in ORDER_FLOW}
    res = {"day": today.isoformat(), "orders": out, "counts": counts,
           "menu": [{"dish": d, "name": v["name"], **({"price": v["price"]} if money else {})}
                    for d, v in catalog.DISHES.items()]}
    if money:
        res["sales_today"] = sum(order_total(o["items"]) for o in rows if o["status"] != "cancelled")
    return res
