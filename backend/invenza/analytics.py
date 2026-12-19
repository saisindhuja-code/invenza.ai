"""Inventory, rush hours and popular dishes. Plain code, no AI: every number is counted.

- rush_hours:   when the restaurant is busy, by weekday and hour (from hourly sales)
- popular:      which dishes and ingredients sell, this week against last week
- usage:        how much of each ingredient is used, at lunch or dinner, by weekday and by week,
                and how that compares with what is bought (over-buying shows up here)
- live_stock:   what is in the kitchen right now, and when something will run out today
- prep_plan:    the chef's day: plates to expect, bookings, and what memory says about today
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from statistics import mean

from . import catalog
from .db import KitchenDB, dish_revenue
from .insights import Index, evidence, same_weekdays, true_plates
from .planner import ceil_half, forecast_plates, plan_order


def last_full_day(as_of: date) -> date:
    """The latest day whose sales are complete (today's are still coming in)."""
    return min(as_of, catalog.DEMO_TODAY - timedelta(days=1))


def _use(plates: dict[str, float], ing: str) -> float:
    return sum(n * catalog.DISHES[d]["recipe"].get(ing, 0.0) for d, n in plates.items())


# -- rush hours ---------------------------------------------------------------------

def hour_profile(db: KitchenDB, weekday: int, end: date, weeks: int = 4) -> dict[int, float]:
    """Share of a day's plates sold in each hour, for this weekday (last `weeks` weeks)."""
    start = end - timedelta(days=7 * weeks - 1)
    by_hour = defaultdict(int)
    for r in db.hourly_between(start, end):
        if date.fromisoformat(r["day"]).weekday() == weekday:
            by_hour[r["hour"]] += r["plates"]
    total = sum(by_hour.values())
    if not total:
        w = catalog.HOUR_WEIGHTS
        total_w = sum(w.values())
        return {h: w[h] / total_w for h in catalog.HOURS}
    return {h: by_hour.get(h, 0) / total for h in catalog.HOURS}


def remaining_share(profile: dict[int, float], now: tuple[int, int]) -> float:
    h, m = now
    return sum(v for hr, v in profile.items() if hr > h) + profile.get(h, 0.0) * (1 - m / 60)


def rush_hours(db: KitchenDB, as_of: date, weeks: int = 4) -> dict:
    end = last_full_day(as_of)
    start = end - timedelta(days=7 * weeks - 1)
    days_per_wd = defaultdict(set)
    grid = defaultdict(float)
    for r in db.hourly_between(start, end):
        d = date.fromisoformat(r["day"])
        days_per_wd[d.weekday()].add(d)
        grid[(d.weekday(), r["hour"])] += r["plates"]
    rows = []
    cells = []
    for wd in range(7):
        n = len(days_per_wd[wd]) or 1
        row = [round(grid[(wd, h)] / n, 1) for h in catalog.HOURS]
        rows.append(row)
        cells += [(wd, h, v) for h, v in zip(catalog.HOURS, row)]
    peaks = sorted(cells, key=lambda c: c[2], reverse=True)[:5]

    def best(hours) -> dict:
        wd, h, v = max((c for c in cells if c[1] in hours), key=lambda c: c[2])
        return {"day": catalog.WEEKDAY_NAMES[wd], "hour": h, "label": f"{catalog.WEEKDAYS[wd]} {catalog.fmt_hour(h)}",
                "plates": v}

    today = db.hourly_between(catalog.DEMO_TODAY, catalog.DEMO_TODAY)
    today_by_hour = defaultdict(int)
    for r in today:
        today_by_hour[r["hour"]] += r["plates"]
    return {
        "from": start.isoformat(), "to": end.isoformat(),
        "label": f"Average plates per hour, {catalog.fmt_day(start)} to {catalog.fmt_day(end)}",
        "hours": catalog.HOURS, "hour_labels": [catalog.fmt_hour(h) for h in catalog.HOURS],
        "days": catalog.WEEKDAYS, "grid": rows,
        "max": max((c[2] for c in cells), default=0),
        "peaks": [{"label": f"{catalog.WEEKDAYS[wd]} {catalog.fmt_hour(h)}", "plates": v} for wd, h, v in peaks],
        "lunch_peak": best(catalog.LUNCH_HOURS),
        "dinner_peak": best(range(17, 24)),
        "today": [today_by_hour.get(h, 0) for h in catalog.HOURS],
    }


# -- popular dishes -----------------------------------------------------------------------

def popular(db: KitchenDB, as_of: date, money: bool) -> dict:
    end = last_full_day(as_of)
    week_end = end - timedelta(days=(end.weekday() + 1) % 7)  # the last Sunday
    this = db.sales_between(week_end - timedelta(days=6), week_end)
    prev = db.sales_between(week_end - timedelta(days=13), week_end - timedelta(days=7))

    def total(rows, dish):
        return sum(r.get(dish, 0) for r in rows.values())

    four = db.sales_between(end - timedelta(days=27), end)
    by_wd = defaultdict(lambda: defaultdict(list))
    for d, r in four.items():
        for dish in catalog.DISHES:
            by_wd[dish][d.weekday()].append(r.get(dish, 0))

    all_plates = sum(total(this, d) for d in catalog.DISHES) or 1
    all_money = sum(total(this, d) * catalog.DISHES[d]["price"] for d in catalog.DISHES) or 1
    dishes = []
    for dish, info in catalog.DISHES.items():
        n, p = total(this, dish), total(prev, dish)
        avg = {wd: mean(v) for wd, v in by_wd[dish].items() if v}
        row = {
            "dish": dish, "name": info["name"], "plates": n, "prev": p,
            "change_pct": round((n - p) / p * 100) if p else None,
            "share_pct": round(n / all_plates * 100),
            "best_day": catalog.WEEKDAY_NAMES[max(avg, key=avg.get)] if avg else None,
            "slow_day": catalog.WEEKDAY_NAMES[min(avg, key=avg.get)] if avg else None,
        }
        if money:
            row["revenue"] = n * info["price"]
            row["revenue_share_pct"] = round(n * info["price"] / all_money * 100)
        dishes.append(row)
    dishes.sort(key=lambda r: r["plates"], reverse=True)

    ingredients = []
    for ing in catalog.STOCK_INGREDIENTS:
        now_kg = sum(_use(r, ing) for r in this.values())
        before = sum(_use(r, ing) for r in prev.values())
        if now_kg:
            ingredients.append({"ingredient": ing, "name": catalog.INGREDIENTS[ing]["name"],
                                "unit": catalog.INGREDIENTS[ing]["unit"], "used": round(now_kg, 1),
                                "prev": round(before, 1),
                                "change_pct": round((now_kg - before) / before * 100) if before else None})
    ingredients.sort(key=lambda r: r["used"], reverse=True)

    today = db.sales_on(catalog.DEMO_TODAY)
    out = {"week": f"{catalog.fmt_day(week_end - timedelta(days=6))} to {catalog.fmt_day(week_end)}",
           "dishes": dishes, "ingredients": ingredients,
           "today": {catalog.DISHES[d]["name"]: n for d, n in today.items() if n}}
    if money:
        out["revenue"] = dish_revenue({d: total(this, d) for d in catalog.DISHES})
        out["prev_revenue"] = dish_revenue({d: total(prev, d) for d in catalog.DISHES})
        out["today_revenue"] = dish_revenue(today)
    return out


# -- ingredient usage (the inventory side of learning from transactions) ---------------------

def usage(db: KitchenDB, idx: Index, as_of: date, weeks: int = 4) -> dict:
    end = last_full_day(as_of)
    start = end - timedelta(days=7 * weeks - 1)
    sales = db.sales_between(start, end)
    days = sorted(sales)
    hourly = db.hourly_between(start, end)
    all_sales = db.sales_between(catalog.HISTORY_START, end)

    out = []
    for ing in catalog.STOCK_INGREDIENTS:
        info = catalog.INGREDIENTS[ing]
        used = {d: _use(r, ing) for d, r in sales.items()}
        demand = {d: _use(true_plates(db, idx, d), ing) for d in days}
        if not any(used.values()):
            continue
        lunch = sum(r["plates"] * catalog.DISHES[r["dish"]]["recipe"].get(ing, 0) for r in hourly
                    if r["hour"] in catalog.LUNCH_HOURS)
        both = sum(r["plates"] * catalog.DISHES[r["dish"]]["recipe"].get(ing, 0) for r in hourly) or 1
        by_wd = defaultdict(list)
        for d, v in used.items():
            by_wd[d.weekday()].append(v)
        weekly = []
        w_start = catalog.HISTORY_START
        while w_start + timedelta(days=6) <= end:
            w_end = w_start + timedelta(days=6)
            weekly.append(round(sum(_use(r, ing) for d, r in all_sales.items() if w_start <= d <= w_end), 1))
            w_start += timedelta(days=7)
        wasted = sum(e.num("qty") for e in idx.waste if e.data.get("ingredient") == ing and start <= e.day <= end)
        n = len(days) or 1
        row = {
            "ingredient": ing, "name": info["name"], "unit": info["unit"],
            "per_day": round(sum(used.values()) / n, 2),
            "demand_per_day": round(sum(demand.values()) / n, 2),
            "wasted": round(wasted, 1),
            "lunch_pct": round(lunch / both * 100),
            "by_weekday": [round(mean(by_wd[wd]), 1) if by_wd[wd] else 0 for wd in range(7)],
            "weekly": weekly,
            "busiest_day": catalog.WEEKDAY_NAMES[max(range(7), key=lambda wd: mean(by_wd[wd]) if by_wd[wd] else 0)],
        }
        row["note"] = _usage_note(row)
        out.append(row)
    return {"from": start.isoformat(), "to": end.isoformat(),
            "label": f"{catalog.fmt_day(start)} to {catalog.fmt_day(end)}", "weeks": weeks,
            "week_labels": [f"W{i + 1}" for i in range(len(out[0]["weekly"]) if out else 0)],
            "ingredients": out}


def _usage_note(r: dict) -> str | None:
    """Only what memory backs up: orders turned away, and food thrown away."""
    u, parts = r["unit"], []
    if r["demand_per_day"] - r["per_day"] >= 0.1:
        parts.append(f"Sold {r['per_day']:g} {u} a day, but demand was {r['demand_per_day']:g} counting the orders "
                     f"turned away when it ran out.")
    if r["wasted"]:
        parts.append(f"{r['wasted']:g} {u} thrown away in these weeks.")
    return " ".join(parts) or None


# -- live stock and run-out alerts -------------------------------------------------------

def live_stock(db: KitchenDB, idx: Index, today: date, now: tuple[int, int]) -> dict:
    opening = db.stock_count(today)
    received = defaultdict(float)
    for r in db.deliveries_between(today, today):
        received[r["ingredient"]] += r["received_qty"] if r["received_qty"] is not None else r["billed_qty"]
    pending = defaultdict(float)
    for r in db.purchase_orders(today):
        if r["status"] == "pending":
            pending[r["ingredient"]] += r["qty"]
    sold = db.sales_on(today)
    waste = defaultdict(float)
    for e in idx.waste:
        if e.day == today:
            waste[e.data.get("ingredient", "")] += e.num("qty")

    fc = forecast_plates(db, idx, today, today)["plates"]
    profile = hour_profile(db, today.weekday(), last_full_day(today))
    share = remaining_share(profile, now)

    rows, alerts = [], []
    for ing in catalog.STOCK_INGREDIENTS:
        info = catalog.INGREDIENTS[ing]
        used = _use(sold, ing)
        left = opening.get(ing, 0.0) + received[ing] - used - waste[ing]
        need_rest = _use(fc, ing) * share
        avail = max(left, 0.0) + pending[ing]
        runout = _runout_time(fc, ing, avail, profile, now) if need_rest > avail + 0.05 else None
        runout_without = (_runout_time(fc, ing, max(left, 0.0), profile, now)
                          if pending[ing] and need_rest > max(left, 0.0) + 0.05 else None)
        if runout:
            status = "short"
        elif runout_without:
            status = "waiting"
        elif need_rest and avail < need_rest * 1.15:
            status = "tight"
        else:
            status = "ok"
        daily = _use(fc, ing)
        row = {
            "ingredient": ing, "name": info["name"], "unit": info["unit"],
            "opening": round(opening.get(ing, 0.0), 2), "received": round(received[ing], 2),
            "pending": round(pending[ing], 2), "used": round(used, 2), "wasted": round(waste[ing], 2),
            "left": round(left, 2), "need_rest_of_day": round(need_rest, 2), "daily_need": round(daily, 2),
            "status": status,
            "runout": runout or runout_without,
            # Days left only matters for staples bought in bulk; daily items are reordered every day.
            "days_cover": round(max(left, 0) / daily, 1) if daily and ing not in catalog.PLAN_INGREDIENTS else None,
        }
        rows.append(row)
        if status == "short":
            alerts.append({"ingredient": ing, "level": "bad",
                           "text": (f"{info['name']}: about {max(left, 0):.1f} {info['unit']} left"
                                    + (f" (+{pending[ing]:g} {info['unit']} still to arrive)" if pending[ing] else "")
                                    + f", but the rest of today needs about {need_rest:.1f}. "
                                      f"At this pace it runs out around {runout}.")})
        elif status == "waiting":
            alerts.append({"ingredient": ing, "level": "warn",
                           "text": (f"{info['name']}: {max(left, 0):.1f} {info['unit']} left and the rest of today needs "
                                    f"about {need_rest:.1f}. {pending[ing]:g} {info['unit']} hasn't arrived yet: without it, "
                                    f"it runs out around {runout_without}.")})
        if row["days_cover"] is not None and row["days_cover"] < 3:
            alerts.append({"ingredient": ing, "level": "warn",
                           "text": f"{info['name']}: about {row['days_cover']:g} days left in the store. Reorder soon."})
    return {"day": today.isoformat(), "now": f"{now[0]:02d}:{now[1]:02d}", "rows": rows, "alerts": alerts,
            "rest_of_day_pct": round(share * 100)}


def _runout_time(fc: dict[str, float], ing: str, avail: float, profile: dict[int, float],
                 now: tuple[int, int]) -> str | None:
    h0, m0 = now
    for h in catalog.HOURS:
        if h < h0:
            continue
        start = m0 if h == h0 else 0
        part = profile.get(h, 0.0) * (60 - start) / 60
        use_h = _use(fc, ing) * part
        if use_h <= 0:
            continue
        if use_h >= avail:
            minute = start + int((avail / use_h) * (60 - start))
            minute = min(55, minute // 5 * 5)
            return f"{catalog.fmt_hour(h)[:-2]}:{minute:02d}{'pm' if h >= 12 else 'am'}"
        avail -= use_h
    return None


def carry_over(stock: dict, ing: str) -> float:
    """What will still be usable tomorrow morning: today's leftovers, for things that keep."""
    if catalog.KEEPS_DAYS.get(ing, 1) < 2:
        return 0.0
    row = next((r for r in stock["rows"] if r["ingredient"] == ing), None)
    if not row:
        return 0.0
    return max(0.0, max(row["left"], 0) + row["pending"] - row["need_rest_of_day"])


# -- the chef's day ----------------------------------------------------------------------

CHEF_REASON_KINDS = {"stockout", "event", "waste"}


def prep_plan(db: KitchenDB, events, idx: Index, today: date, now: tuple[int, int]) -> dict:
    fc = forecast_plates(db, idx, today, today)
    profile = hour_profile(db, today.weekday(), last_full_day(today))
    lunch_share = sum(v for h, v in profile.items() if h in catalog.LUNCH_HOURS)
    sold = db.sales_on(today)
    dishes = []
    for dish, info in catalog.DISHES.items():
        exp = fc["plates"].get(dish, 0)
        lunch = round(exp * lunch_share)
        dishes.append({"dish": dish, "name": info["name"], "expected": round(exp), "lunch": lunch,
                       "dinner": max(0, round(exp) - lunch), "sold": sold.get(dish, 0)})
    bookings = [dict(r) for r in db.reservations(today, today) if r["status"] in ("booked", "seated", "done")]
    covers_lunch = sum(r["party"] for r in bookings if int(r["time"][:2]) in catalog.LUNCH_HOURS)
    covers_dinner = sum(r["party"] for r in bookings) - covers_lunch
    plan = plan_order(db, events, today, today)
    notes = []
    for line in plan["lines"]:
        for r in line["reasons"]:
            if r.get("kind") in CHEF_REASON_KINDS:
                notes.append({"item": line["name"], "text": r["text"], "evidence": r["evidence"][:2]})
    stock = live_stock(db, idx, today, now)
    peak = max(profile, key=profile.get)
    return {
        "day": today.isoformat(), "label": catalog.fmt_day(today),
        "event": fc["event"]["label"] if fc["event"] else None,
        "dishes": dishes, "total_expected": sum(d["expected"] for d in dishes),
        "bookings": [{"time": r["time"], "party": r["party"], "table": r["table_no"], "notes": r["notes"],
                      "status": r["status"]} for r in bookings],
        "covers": {"lunch": covers_lunch, "dinner": covers_dinner},
        "peak": f"{catalog.fmt_hour(peak)}–{catalog.fmt_hour(peak + 1)}",
        "notes": notes, "stock": stock,
        "prep": [{"ingredient": ing, "name": catalog.INGREDIENTS[ing]["name"], "unit": catalog.INGREDIENTS[ing]["unit"],
                  "need": ceil_half(_use(fc["plates"], ing))} for ing in catalog.STOCK_INGREDIENTS
                 if _use(fc["plates"], ing) >= 0.1],
    }


def kitchen_memory(idx: Index, kinds: set[str], limit: int = 8) -> list[dict]:
    evs = [e for e in idx.events if e.kind in kinds]
    return evidence(evs)[:limit]
