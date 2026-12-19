"""Suggestions for the owner: which supplier to trust, and which regional dishes to add.

Every number is computed here from bills, sales and memory. Nothing is made up by an AI.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from statistics import mean

from . import catalog
from .db import KitchenDB
from .insights import Index, evidence, short_amounts


def supplier_scorecard(db: KitchenDB, idx: Index, as_of: date) -> dict:
    rows = []
    bills = db.deliveries_between(catalog.HISTORY_START, as_of)
    for code, s in catalog.SUPPLIERS.items():
        mine = [r for r in bills if r["supplier"] == code]
        days = sorted({r["day"] for r in mine})
        if not days:
            rows.append({"code": code, "name": s["name"], "supplies": _supplies(code), "deliveries": 0,
                         "verdict": "New", "score": None, "late": 0, "short": 0, "quality": 0,
                         "on_time_pct": None, "short_pct": None, "lost_to_short_rs": 0, "price_changes": 0,
                         "evidence": [], "summary": "No deliveries recorded yet."})
            continue
        late = [e for e in idx.late if e.data.get("supplier") == code and e.day <= as_of]
        short = [e for e in idx.short if e.data.get("supplier") == code and e.day <= as_of]
        quality = [e for e in idx.quality if e.data.get("supplier") == code and e.day <= as_of]
        prices = [e for e in idx.prices if e.data.get("supplier") == code and e.day <= as_of]
        weighed_days = len({r["day"] for r in mine if r["ingredient"] in {e.data.get("ingredient") for e in short}}) \
            or len(days)
        lost_kg = defaultdict(float)
        for e in short:
            amounts = short_amounts(e)  # None when the note gave no billed/received amounts
            if amounts:
                lost_kg[e.data.get("ingredient", "")] += amounts[0] - amounts[1]
        lost_rs = sum(kg * s["prices"].get(ing, 0) for ing, kg in lost_kg.items())
        score = max(0, 100 - 4 * len(late) - 3 * len(short) - 8 * len(quality) - 3 * len(prices))
        verdict = "Reliable" if score >= 85 else "Watch" if score >= 60 else "Problem"
        parts = []
        if late:
            parts.append(f"late {len(late)} time{'s' if len(late) > 1 else ''}")
        if short:
            parts.append(f"short on {len(short)} of {weighed_days} deliveries")
        if quality:
            parts.append(f"{len(quality)} quality complaint{'s' if len(quality) > 1 else ''}")
        if prices:
            parts.append(f"{len(prices)} price rise{'s' if len(prices) > 1 else ''}")
        rows.append({
            "code": code, "name": s["name"], "supplies": _supplies(code), "deliveries": len(days),
            "late": len(late), "short": len(short), "quality": len(quality), "price_changes": len(prices),
            # Late *days*, capped at the delivery days: two notes about one late morning, or a late
            # note for a day with no bill, used to push this below zero.
            "on_time_pct": round((1 - min(len({e.day for e in late}), len(days)) / len(days)) * 100),
            "short_pct": round(len(short) / weighed_days * 100) if short else 0,
            "lost_to_short_rs": round(lost_rs, -1),
            "score": score, "verdict": verdict,
            "summary": ("No problems remembered." if not parts else "; ".join(parts).capitalize() + "."),
            "evidence": evidence(late + short + quality + prices)[:6],
        })
    return {"suppliers": rows, "advice": _supplier_advice(db, idx, rows, as_of)}


def _supplies(code: str) -> list[str]:
    return [catalog.INGREDIENTS[i]["name"] for i in catalog.SUPPLIERS[code]["prices"]]


def _supplier_advice(db: KitchenDB, idx: Index, rows: list[dict], as_of: date) -> list[dict]:
    by = {r["code"]: r for r in rows}
    advice = []
    start = as_of - timedelta(days=27)
    recent = db.deliveries_between(start, as_of)

    # Ingredients with a choice of supplier: is the cheaper one worth the trouble?
    for ing in catalog.PLAN_INGREDIENTS:
        options = catalog.supplier_for(ing)
        if len(options) < 2:
            continue
        cheap = min(options, key=lambda c: db.latest_price(c, ing, as_of))
        other = [c for c in options if c != cheap]
        best = max(other, key=lambda c: by[c]["score"] or 0)
        # A supplier with no deliveries yet has no score: there is nothing to compare.
        if by[cheap]["score"] is None or by[best]["score"] is None or by[cheap]["score"] >= by[best]["score"]:
            continue
        kg_week = sum(r["billed_qty"] for r in recent if r["ingredient"] == ing and r["supplier"] == cheap) / 4
        extra = db.latest_price(best, ing, as_of) - db.latest_price(cheap, ing, as_of)
        problems = [e for e in idx.late + idx.quality if e.data.get("supplier") == cheap
                    and e.data.get("ingredient") in (ing, None, "")]
        unit = catalog.INGREDIENTS[ing]["unit"]
        b = by[best]
        # Say what the better supplier's record really is (it used to always say "has none of these").
        best_record = (f"{catalog.SUPPLIERS[best]['short']} has none of these." if not b["late"] and not b["quality"] else
                       f"{catalog.SUPPLIERS[best]['short']} was late {_times(b['late'])} and had "
                       f"{_complaints(b['quality'])}.")
        advice.append({
            "title": f"Buy all {catalog.INGREDIENTS[ing]['name'].lower()} from {catalog.SUPPLIERS[best]['short']}?",
            "text": (f"{catalog.SUPPLIERS[cheap]['short']} is Rs {extra:g}/{unit} cheaper, but was late {_times(by[cheap]['late'])} "
                     f"and had {_complaints(by[cheap]['quality'])}. {best_record} Switching the "
                     f"~{kg_week:.0f} {unit} a week you still buy from {catalog.SUPPLIERS[cheap]['short']} costs about "
                     f"Rs {round(kg_week * extra, -1):,.0f} more a week."),
            "evidence": evidence(problems)[:4],
        })

    # Single-supplier items with repeated problems: get a second quote.
    for r in rows:
        if r["short"] >= 3 or r["quality"] >= 2:
            only = [i for i in catalog.SUPPLIERS[r["code"]]["prices"] if len(catalog.supplier_for(i)) == 1]
            if not only:
                continue
            evs = [e for e in idx.short + idx.quality if e.data.get("supplier") == r["code"]]
            advice.append({
                "title": f"Get a second quote for {', '.join(catalog.INGREDIENTS[i]['name'].lower() for i in only)}",
                "text": (f"{r['name']} is your only supplier for these and was {r['summary'].lower()} "
                         f"Short deliveries have cost about Rs {r['lost_to_short_rs']:,.0f} so far. Weigh every "
                         f"delivery and ask for a credit note when it's short."),
                "evidence": evidence(evs)[:4],
            })

    for e in idx.prices:
        if (as_of - e.day).days <= 42:
            old, new = e.num("old_price"), e.num("new_price")
            if old and new > old:
                ing = catalog.INGREDIENTS.get(e.data.get("ingredient", ""))
                # "Paneer ka rate 400 se 430" names no supplier: that used to crash this page.
                who = catalog.SUPPLIERS.get(e.data.get("supplier", ""), {}).get("name", "The price")
                advice.append({
                    "title": f"{ing['name'] if ing else 'A price'} costs {round((new - old) / old * 100)}% more since "
                             f"{catalog.fmt_day(e.day)}",
                    "text": (f"{who} went from Rs {old:g} to Rs {new:g} per {ing['unit'] if ing else 'unit'}. "
                             f"Ask other vendors for a quote."),
                    "evidence": evidence([e]),
                })
    return advice


def _times(n: int) -> str:
    return f"{n} time{'' if n == 1 else 's'}"


def _complaints(n: int) -> str:
    return f"{n} quality complaint{'' if n == 1 else 's'}"


def dish_ideas(db: KitchenDB, idx: Index, as_of: date) -> dict:
    """Regional dishes worth adding, ranked by what they would do for this kitchen."""
    waste_by_ing = defaultdict(list)
    for e in idx.waste:
        if (as_of - e.day).days <= 42 and e.num("qty") > 0:  # a note with no amount can't be turned into plates
            waste_by_ing[e.data.get("ingredient", "")].append(e)
    stockout_wd = defaultdict(int)
    for d, day_events in idx.stockouts.items():
        if (as_of - d).days <= 42:
            for ing in {e.data.get("ingredient", "chicken") for e in day_events}:  # once per night per item
                stockout_wd[(ing, d.weekday())] += 1

    ideas = []
    for idea in catalog.DISH_IDEAS:
        cost = sum(q * catalog.list_price(i) for i, q in idea["recipe"].items()) + idea.get("extra_cost", 0)
        cost_pct = round(cost / idea["price"] * 100)
        reasons, cautions = [], []
        score = 0.0
        for ing, q in idea["recipe"].items():
            wasted = waste_by_ing.get(ing, [])
            if len(wasted) >= 2:
                avg = mean(e.num("qty") for e in wasted)
                wds = defaultdict(int)
                for e in wasted:
                    wds[e.day.weekday()] += 1
                wd = max(wds, key=wds.get)
                plates = int(avg / q)
                reasons.append({
                    "text": (f"Uses {catalog.INGREDIENTS[ing]['name'].lower()} you now throw away: about {avg:.1f} "
                             f"{catalog.INGREDIENTS[ing]['unit']} on {len(wasted)} days in the last 6 weeks, mostly "
                             f"{catalog.WEEKDAY_NAMES[wd]}s. That is about {plates} plates. Try it as a "
                             f"{catalog.WEEKDAY_NAMES[wd]} special."),
                    "evidence": evidence(wasted)[:3]})
                score += 3
            for (s_ing, wd), n in stockout_wd.items():
                if s_ing == ing and n >= 2:
                    cautions.append(f"Needs {catalog.INGREDIENTS[ing]['name'].lower()}, which already runs out on "
                                    f"{catalog.WEEKDAY_NAMES[wd]}s: launch it on other days or order more.")
                    score -= 1
        if not idea["new"]:
            reasons.append({"text": "No new ingredients or suppliers needed.", "evidence": []})
            score += 1.5
        if cost_pct <= 32:
            score += 1
        ideas.append({
            "name": idea["name"], "region": idea["region"], "price": idea["price"],
            "food_cost": round(cost), "food_cost_pct": cost_pct, "new_items": idea["new"],
            "reasons": reasons, "cautions": sorted(set(cautions)), "score": round(score, 1),
        })
    ideas.sort(key=lambda i: (i["score"], -i["food_cost_pct"]), reverse=True)
    return {"ideas": ideas,
            "note": "Food cost = recipe at your current supplier prices plus a rough allowance for spices and new items. Gas and staff are not counted."}
