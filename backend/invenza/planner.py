"""Tonight's order: three numbers per ingredient, and the reasons behind the last one.

- usual:       what Ravi ordered last time on this weekday (from the bills)
- sales_only:  a forecast from POS sales alone, like a billing system would make
- recommended: Invenza.ai's number, which adds what only memory knows:
               orders turned away, match nights, waste, and supplier habits

Code does all the maths. Memory supplies the evidence.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from statistics import mean

from . import catalog
from .db import KitchenDB
from .insights import Index, evidence, event_uplift, lost_of, same_weekdays, short_amounts, true_plates
from .memory import MemoryEvent


def ceil_half(x: float) -> float:
    return math.ceil(x * 2 - 1e-9) / 2


def next_weekday(after: date, weekday: int) -> date:
    days = (weekday - after.weekday()) % 7 or 7
    return after + timedelta(days=days)


def _need(plates: dict[str, float], ingredient: str) -> float:
    return sum(n * catalog.DISHES[d]["recipe"].get(ingredient, 0.0) for d, n in plates.items())


def _avg_plates(rows: list[dict[str, int]]) -> dict[str, float]:
    if not rows:
        return {}
    return {d: mean(r.get(d, 0) for r in rows) for d in catalog.DISHES}


def _upcoming_event(day: date) -> dict | None:
    return next((e for e in catalog.UPCOMING_EVENTS if e["date"] == day), None)


def forecast_plates(db: KitchenDB, idx: Index, target: date, as_of: date, use_memory: bool = True) -> dict:
    """Plates expected per dish on `target`.

    Memory forecast: normal nights only, plates sold plus orders turned away, times the uplift of a
    known busy night. Returns the forecast and what went into it."""
    normal_days = same_weekdays(target, as_of, n=4, skip=set(idx.event_nights))
    normal_days = [d for d in normal_days if db.sales_on(d)]
    plates = _avg_plates([true_plates(db, idx, d) for d in normal_days])
    upcoming = _upcoming_event(target)
    uplift, uplift_events = ({}, [])
    if upcoming and use_memory:
        uplift, uplift_events = event_uplift(db, idx, upcoming["event"], as_of)
        if plates:
            plates = {d: n * uplift.get(d, 1.0) for d, n in plates.items()}
    return {"plates": plates, "event": upcoming, "uplift": uplift, "uplift_events": uplift_events}


def plan_order(db: KitchenDB, events: list[MemoryEvent], target: date, as_of: date,
               use_memory: bool = True) -> dict:
    events = [e for e in events if e.day <= as_of]  # never peek past the replay date
    idx = Index.build(events if use_memory else [])
    wd = target.weekday()
    wd_name = catalog.WEEKDAY_NAMES[wd]

    # Sales-only forecast: the last 4 same weekdays, plates sold.
    hist_days = same_weekdays(target, as_of, n=4)
    sales_rows = [db.sales_on(d) for d in hist_days]
    sales_rows = [r for r in sales_rows if r]
    sales_plates = _avg_plates(sales_rows)

    fc = forecast_plates(db, idx, target, as_of, use_memory)
    mem_plates, upcoming, uplift, uplift_events = fc["plates"], fc["event"], fc["uplift"], fc["uplift_events"]

    lines = []
    for ing in catalog.PLAN_INGREDIENTS:
        unit = catalog.INGREDIENTS[ing]["unit"]
        last_bill = _last_bill(db, ing, hist_days)
        usual = last_bill["billed_qty"] if last_bill else (None if _dairy(ing) else catalog.DEFAULT_ORDER[ing])
        sales_only = ceil_half(_need(sales_plates, ing) * (1 + catalog.SAFETY_BUFFER)) if sales_plates else catalog.DEFAULT_ORDER[ing]
        recommended = ceil_half(_need(mem_plates, ing) * (1 + catalog.SAFETY_BUFFER)) if mem_plates else sales_only

        reasons: list[dict] = []
        warnings: list[dict] = []

        # Orders turned away.
        uses = [d for d in catalog.DISHES if catalog.DISHES[d]["recipe"].get(ing)]
        so_here = [e for e in (idx.stockout(d, ing) for d in hist_days) if e]
        if so_here:
            lost = [sum(lost_of(e).get(d, 0) for d in uses) for e in so_here]
            money = mean(sum(catalog.DISHES[d]["price"] * n for d, n in lost_of(e).items()) for e in so_here)
            reasons.append({
                "kind": "stockout",
                "text": (f"Ran out on {catalog.of_last(len(so_here), len(hist_days), wd_name)}, about "
                         f"{round(mean(lost))} orders turned away each time. Sales alone can't see those orders."),
                "money": f"about Rs {round(money, -1):,.0f} of sales lost each time",  # owner only
                "evidence": evidence(so_here),
            })

        # Busy night ahead.
        if upcoming and uplift and any(d in uplift for d in uses):
            # Name the dish that uses the most of this ingredient.
            dish = max(uses, key=lambda d: mem_plates.get(d, 0) * catalog.DISHES[d]["recipe"][ing])
            pct = round((uplift.get(dish, 1.0) - 1) * 100)
            if pct > 3:
                reasons.append({
                    "kind": "event",
                    "text": (f"{upcoming['label']}: on the {len(uplift_events)} match nights I remember, "
                             f"{catalog.DISHES[dish]['short']} sold about {pct}% more."),
                    "evidence": evidence(uplift_events[-4:]),
                })

        # Thrown away on this weekday.
        waste_here = [e for e in idx.waste if e.data.get("ingredient") == ing and e.day in hist_days]
        waste_days = sorted({e.day for e in waste_here})
        if len(waste_days) >= 2 and usual and usual > recommended:
            amounts = [e.num("qty") for e in waste_here if e.num("qty") > 0]
            what = f"{mean(amounts):.1f} {unit}" if amounts else "some"
            reasons.append({
                "kind": "waste",
                "text": (f"Your usual {usual:g} {unit} is too much on {wd_name}s: {what} was thrown away on "
                         f"{catalog.of_last(len(waste_days), len(hist_days), wd_name)}. Order only what {wd_name} needs."),
                "evidence": evidence(waste_here),
            })

        supplier, sup_reasons = _choose_supplier(db, idx, ing, target, as_of, last_bill)
        reasons += sup_reasons
        price = db.latest_price(supplier, ing, as_of)

        # Supplier habits worth a warning.
        recent = [date.fromisoformat(r["day"]) for r in db.deliveries_between(catalog.HISTORY_START, as_of, ing)
                  if r["supplier"] == supplier][-8:]
        short = [e for e in idx.short if e.data.get("supplier") == supplier and e.data.get("ingredient") == ing
                 and e.day in recent]
        short_days = {e.day for e in short}
        if len(short_days) >= 2:
            # Notes without both amounts ("paneer kam aaya") count as a short delivery but not in the %.
            measured = [m for m in (short_amounts(e) for e in short) if m]
            missing = f" (about {round(mean((b - r) / b * 100 for b, r in measured))}% missing)" if measured else ""
            warnings.append({
                "kind": "short",
                "text": (f"Weigh it on arrival: {catalog.SUPPLIERS[supplier]['short']} delivered short on "
                         f"{catalog.of_last(len(short_days), len(recent), 'delivery', 'deliveries')}{missing}."),
                "evidence": evidence(short),
            })
        for p in idx.prices:
            if p.data.get("ingredient") == ing and p.data.get("supplier") == supplier and (as_of - p.day).days <= 28:
                warnings.append({"kind": "price", "text": f"Price went up on {catalog.fmt_day(p.day)}: {p.summary}",
                                 "evidence": evidence([p])})
        quality = [e for e in idx.quality if e.data.get("supplier") == supplier and e.data.get("ingredient") == ing
                   and (as_of - e.day).days <= 42]
        if quality:
            warnings.append({"kind": "quality",
                             "text": (f"Check quality on arrival: {len(quality)} complaint"
                                      f"{'s' if len(quality) > 1 else ''} about "
                                      f"{catalog.SUPPLIERS[supplier]['short']}'s {catalog.INGREDIENTS[ing]['name'].lower()} "
                                      f"in the last 6 weeks."),
                             "evidence": evidence(quality)})

        lines.append({
            "ingredient": ing,
            "name": catalog.INGREDIENTS[ing]["name"],
            "unit": unit,
            "usual": usual,
            "sales_only": sales_only,
            "recommended": recommended,
            "supplier": {"code": supplier, "name": catalog.SUPPLIERS[supplier]["name"], "price": price},
            "usual_supplier": last_bill["supplier"] if last_bill else None,
            "cost": round(recommended * price),
            "reasons": reasons,
            "warnings": warnings,
        })

    return {
        "target": target.isoformat(),
        "target_label": catalog.fmt_day(target),
        "weekday": wd_name,
        "as_of": as_of.isoformat(),
        "event": {"event": upcoming["event"], "label": upcoming["label"]} if upcoming else None,
        "memory_used": use_memory and bool(events),
        "memory_events": len(events) if use_memory else 0,
        "history_days": [d.isoformat() for d in hist_days],
        "lines": lines,
        "total_cost": sum(l["cost"] for l in lines),
        "headline": _headline(lines, wd_name),
    }


def _dairy(ing: str) -> bool:
    return ing in catalog.SUPPLIERS["C"]["prices"]


def _last_bill(db: KitchenDB, ing: str, hist_days: list[date]):
    for d in hist_days:  # newest first
        rows = db.deliveries_between(d, d, ing)
        if rows:
            return rows[0]
    return None


def _choose_supplier(db: KitchenDB, idx: Index, ing: str, target: date, as_of: date, last_bill) -> tuple[str, list[dict]]:
    wd = catalog.WEEKDAYS[target.weekday()]
    candidates = catalog.supplier_for(ing)
    reasons: list[dict] = []
    allowed = list(candidates)

    # Newest rule first, so a newer rule wins over an older one it contradicts.
    for r in reversed(idx.rules):
        if r.data.get("ingredient") not in (ing, None, "", "any") or r.data.get("weekday") not in (wd, "any", "", None):
            continue
        avoid, prefer = r.data.get("supplier_avoid"), r.data.get("prefer")
        when = f" on {catalog.WEEKDAY_NAMES[target.weekday()]}s" if r.data.get("weekday") == wd else ""
        changed = False
        if avoid in allowed and len(allowed) > 1:
            allowed.remove(avoid)
            changed = True
        # "Sri Lakshmi se hi lo" / "only buy from X" names only the supplier to use. It used to be
        # saved and shown as a rule but never followed.
        if prefer in allowed and len(allowed) > 1:
            allowed = [prefer]
            changed = True
        if not changed:
            continue
        if avoid in catalog.SUPPLIERS:
            text = (f"Your rule: not {catalog.SUPPLIERS[avoid]['short']}{when}"
                    + (f", use {catalog.SUPPLIERS[prefer]['short']}" if prefer in catalog.SUPPLIERS else "") + ".")
        else:
            text = f"Your rule: buy {catalog.INGREDIENTS[ing]['name'].lower()} from {catalog.SUPPLIERS[prefer]['short']}{when}."
        reasons.append({"kind": "rule", "text": text, "evidence": evidence([r])})

    for code in list(allowed):
        late = [e for e in idx.late if e.data.get("supplier") == code and e.day.weekday() == target.weekday()
                and e.data.get("ingredient") in (ing, None, "")]
        if len(late) >= 2 and len(allowed) > 1:
            allowed.remove(code)
            reasons.append({
                "kind": "late",
                "text": (f"{catalog.SUPPLIERS[code]['short']} was late on {len(late)} "
                         f"{catalog.WEEKDAY_NAMES[target.weekday()]} mornings, so not them."),
                "evidence": evidence(late),
            })

    chosen = min(allowed, key=lambda c: db.latest_price(c, ing, as_of))
    cheapest = min(candidates, key=lambda c: db.latest_price(c, ing, as_of))
    if reasons and chosen != cheapest:
        extra = db.latest_price(chosen, ing, as_of) - db.latest_price(cheapest, ing, as_of)
        cheap_late = [e for e in idx.late if e.data.get("supplier") == cheapest
                      and e.day.weekday() == target.weekday()]
        chosen_late = [e for e in idx.late if e.data.get("supplier") == chosen]
        name = catalog.SUPPLIERS[chosen]["short"]
        if cheap_late and not chosen_late:
            text = (f"{name} costs Rs {extra:g}/kg more, but {catalog.SUPPLIERS[cheapest]['short']} was late on "
                    f"{len(cheap_late)} {catalog.WEEKDAY_NAMES[target.weekday()]}s and {name} never has been.")
        else:
            text = f"{name} costs Rs {extra:g}/kg more."
        reasons.append({"kind": "cost", "text": text, "evidence": evidence(cheap_late)})
    return chosen, reasons


def _headline(lines: list[dict], wd_name: str) -> str:
    changed = [l for l in lines if l["reasons"] and l["usual"] is not None and l["recommended"] != l["usual"]]
    if not changed:
        return f"Nothing unusual remembered for {wd_name}. Order the usual amounts."
    top = max(changed, key=lambda l: abs(l["recommended"] - l["usual"]) * l["supplier"]["price"])
    verb = "more" if top["recommended"] > top["usual"] else "less"
    return (f"Order {top['recommended']:g} {top['unit']} {top['name'].lower()} from {top['supplier']['name']} "
            f"for {wd_name} ({verb} than your usual {top['usual']:g} {top['unit']}).")
