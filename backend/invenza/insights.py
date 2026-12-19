"""What the kitchen's memory adds up to. Plain code, no AI: every number here is counted.

Sales come from the database (what the POS saw). The reasons come from memory:
which nights ran out and how many orders were lost, who delivered late, what
was thrown away, which nights were match nights.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import mean

from . import catalog
from .db import KitchenDB
from .memory import MemoryEvent


def evidence(events: list[MemoryEvent]) -> list[dict]:
    return [
        {
            "date": e.day.isoformat(),
            "day_label": catalog.fmt_day(e.day),
            "time": e.time,
            "author": e.author,
            "note": e.note,
            "summary": e.summary,
        }
        for e in sorted(events, key=lambda e: e.day, reverse=True)
    ]


def lost_of(e: MemoryEvent) -> dict[str, int]:
    """Orders turned away in one run-out report, by dish."""
    return {dish: int(e.num(f"lost_{dish}")) for dish in catalog.DISHES if e.num(f"lost_{dish}")}


def short_amounts(e: MemoryEvent) -> tuple[float, float] | None:
    """(billed, received) of a short delivery, or None when the note didn't give both numbers.

    A note like "paneer kam aaya" is still remembered and counted, but it has no amounts to do
    sums with (dividing by its missing billed amount used to crash the planner)."""
    billed, received = e.num("billed_kg"), e.num("received_kg")
    if billed <= 0 or "received_kg" not in e.data or not 0 <= received <= billed:
        return None
    return billed, received


def known_ingredient(key: str | None) -> bool:
    return key in catalog.INGREDIENTS


def known_supplier(code: str | None) -> bool:
    return code in catalog.SUPPLIERS


@dataclass
class Index:
    """Memory events sorted into the questions the planner asks."""

    events: list[MemoryEvent]
    stockouts: dict[date, list[MemoryEvent]] = field(default_factory=dict)
    event_nights: dict[date, MemoryEvent] = field(default_factory=dict)
    late: list[MemoryEvent] = field(default_factory=list)
    short: list[MemoryEvent] = field(default_factory=list)
    waste: list[MemoryEvent] = field(default_factory=list)
    rules: list[MemoryEvent] = field(default_factory=list)
    prices: list[MemoryEvent] = field(default_factory=list)
    quality: list[MemoryEvent] = field(default_factory=list)

    @classmethod
    def build(cls, events: list[MemoryEvent]) -> "Index":
        idx = cls(events=events)
        for e in events:
            if e.kind == "stockout":
                # A list per day: chicken and paneer can both run out on the same night.
                idx.stockouts.setdefault(e.day, []).append(e)
            elif e.kind == "event_demand":
                idx.event_nights[e.day] = e
            elif e.kind == "late_delivery":
                idx.late.append(e)
            elif e.kind == "short_weight":
                idx.short.append(e)
            elif e.kind == "waste":
                idx.waste.append(e)
            elif e.kind == "rule":
                idx.rules.append(e)
            elif e.kind == "price_change":
                idx.prices.append(e)
            elif e.kind == "quality":
                idx.quality.append(e)
        return idx

    def lost(self, day: date) -> dict[str, int]:
        """Orders turned away on a day, across every run-out reported that day."""
        out: dict[str, int] = {}
        for e in self.stockouts.get(day, []):
            for dish, n in lost_of(e).items():
                out[dish] = out.get(dish, 0) + n
        return out

    def stockout(self, day: date, ingredient: str) -> MemoryEvent | None:
        """The run-out of one ingredient on a day (the report with the most lost orders, if it was
        reported twice)."""
        found = [e for e in self.stockouts.get(day, []) if e.data.get("ingredient", "chicken") == ingredient]
        return max(found, key=lambda e: sum(lost_of(e).values())) if found else None

    def event_kind(self, day: date) -> str | None:
        e = self.event_nights.get(day)
        return e.data.get("event") if e else None


def same_weekdays(target: date, as_of: date, n: int = 4, skip: set[date] | None = None) -> list[date]:
    """The last `n` days before `target` with the same weekday that the app already knows about.

    Today is never one of them: its sales are still coming in."""
    out = []
    d = target - timedelta(days=7)
    while d >= catalog.HISTORY_START and len(out) < n:
        if d <= as_of and d < catalog.DEMO_TODAY and (not skip or d not in skip):
            out.append(d)
        d -= timedelta(days=7)
    return out


def true_plates(db: KitchenDB, idx: Index, day: date) -> dict[str, int]:
    """Plates people wanted: sold (POS) plus orders turned away (memory)."""
    sold = db.sales_on(day)
    lost = idx.lost(day)
    return {dish: sold.get(dish, 0) + lost.get(dish, 0) for dish in catalog.DISHES}


def event_uplift(db: KitchenDB, idx: Index, kind: str, as_of: date) -> tuple[dict[str, float], list[MemoryEvent]]:
    """How much more each dish sells on this kind of night, from past nights in memory."""
    nights = [e for d, e in sorted(idx.event_nights.items()) if e.data.get("event") == kind and d <= as_of]
    ratios: dict[str, list[float]] = defaultdict(list)
    used: list[MemoryEvent] = []
    special = set(idx.event_nights)
    for e in nights:
        base_days = same_weekdays(e.day + timedelta(days=7 * 5), as_of, n=4, skip=special | {e.day})
        base_days = [d for d in base_days if abs((d - e.day).days) <= 35]
        if not base_days:
            continue
        night = true_plates(db, idx, e.day)
        base = {dish: mean(true_plates(db, idx, d)[dish] for d in base_days) for dish in catalog.DISHES}
        for dish in catalog.DISHES:
            if base[dish] > 0:
                ratios[dish].append(night[dish] / base[dish])
        used.append(e)
    uplift = {dish: round(mean(r), 2) for dish, r in ratios.items() if r}
    return uplift, used


@dataclass
class Lesson:
    key: str
    text: str
    events: list[MemoryEvent]
    weight: float  # rough money at stake, for ordering the list

    def to_dict(self) -> dict:
        return {"key": self.key, "text": self.text, "evidence": evidence(self.events)}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _not_recently(n: int, day_name: str) -> str:
    """', but not on any of the last 4 Fridays' (nothing when there are no recent days to name)."""
    if n == 0:
        return ""
    return f", but not on the last {day_name}" if n == 1 else f", but not on any of the last {n} {day_name}s"


def lessons(db: KitchenDB, idx: Index, as_of: date) -> list[Lesson]:
    out: list[Lesson] = []

    # 1. Running out, by weekday.
    by_wd: dict[tuple[str, int], dict[date, MemoryEvent]] = defaultdict(dict)
    for day_events in idx.stockouts.values():
        for e in day_events:
            ing = e.data.get("ingredient", "chicken")
            by_wd[(ing, e.day.weekday())][e.day] = idx.stockout(e.day, ing)  # one per night
    for (ing, wd), days in by_wd.items():
        evs = sorted(days.values(), key=lambda e: e.day)
        if len(evs) < 2:
            continue
        last4 = same_weekdays(as_of + timedelta(days=(wd - as_of.weekday()) % 7 or 7), as_of, n=4)
        hit = [d for d in last4 if idx.stockout(d, ing)]
        # Average over the same recent days the sentence counts, so it matches the order card.
        recent = [idx.stockout(d, ing) for d in hit] or evs
        lost_each = [sum(lost_of(e).values()) for e in recent]
        money = mean(sum(catalog.DISHES[k]["price"] * v for k, v in lost_of(e).items()) for e in recent)
        name = catalog.INGREDIENTS.get(ing, {"name": ing.title()})["name"]
        wd_name = catalog.WEEKDAY_NAMES[wd]
        lost_text = (f", about {round(mean(lost_each))} orders turned away each time "
                     f"(about Rs {round(money, -1):,.0f} of sales)" if mean(lost_each) else "")
        if hit:
            text = (f"{name} runs out on {wd_name}s: {catalog.of_last(len(hit), len(last4), wd_name)}{lost_text}. "
                    f"The POS only sees the plates that were sold.")
        else:
            text = f"{name} ran out on {_plural(len(evs), wd_name)} in memory{lost_text}{_not_recently(len(last4), wd_name)}."
        out.append(Lesson(key=f"stockout-{ing}-{wd}", text=text, events=evs, weight=money * len(hit)))

    # 2. Late suppliers.
    late_by: dict[tuple[str, int], list[MemoryEvent]] = defaultdict(list)
    for e in idx.late:
        late_by[(e.data.get("supplier", "?"), e.day.weekday())].append(e)
    for (sup, wd), evs in late_by.items():
        if len(evs) < 2:
            continue
        name = catalog.SUPPLIERS.get(sup, {}).get("name", "A supplier" if sup == "?" else sup)
        worst = max(int(e.num("minutes_late")) for e in evs)
        wd_name = catalog.WEEKDAY_NAMES[wd]
        rule = next((r for r in reversed(idx.rules) if r.data.get("supplier_avoid") == sup
                     and r.data.get("weekday") in (catalog.WEEKDAYS[wd], "any", "", None)), None)
        text = f"{name} is late on {wd_name} mornings: {_plural(len(evs), 'time')}"
        text += f", up to {worst} minutes late." if worst > 0 else "."
        if rule:
            # Say what the rule actually says (it used to always claim "chicken comes from Sri Lakshmi").
            ing = rule.data.get("ingredient")
            what = catalog.INGREDIENTS[ing]["name"].lower() if known_ingredient(ing) else "anything"
            prefer = rule.data.get("prefer")
            text += (f" Since your rule on {catalog.fmt_day(rule.day)}, {wd_name} {what} comes from "
                     f"{catalog.SUPPLIERS[prefer]['short']}." if known_supplier(prefer) else
                     f" Since your rule on {catalog.fmt_day(rule.day)}, you don't buy {what} from them on {wd_name}s.")
        out.append(Lesson(key=f"late-{sup}-{wd}", text=text, events=evs + ([rule] if rule else []), weight=1500))

    # 3. Short weight.
    short_by: dict[tuple[str, str], list[MemoryEvent]] = defaultdict(list)
    for e in idx.short:
        short_by[(e.data.get("supplier", "?"), e.data.get("ingredient", "?"))].append(e)
    for (sup, ing), evs in short_by.items():
        # A note may not name the supplier or the item ("chicken kam aaya"): it is still in memory,
        # but there is nobody to blame and nothing to price, so it gets no lesson of its own.
        if len(evs) < 2 or not known_supplier(sup) or not known_ingredient(ing):
            continue
        deliveries = [r for r in db.deliveries_between(catalog.HISTORY_START, as_of, ing) if r["supplier"] == sup]
        recent = deliveries[-8:]
        recent_days = {date.fromisoformat(r["day"]) for r in recent}
        hit_days = {e.day for e in evs if e.day in recent_days}
        measured = [m for m in (short_amounts(e) for e in evs) if m]
        pct = mean((b - r) / b * 100 for b, r in measured) if measured else None
        kg_lost = sum(b - r for b, r in measured)
        price = catalog.SUPPLIERS[sup]["prices"].get(ing, 0)
        unit = catalog.INGREDIENTS[ing]["unit"]
        how_often = (catalog.of_last(len(hit_days), len(recent), "delivery", "deliveries") if recent
                     else _plural(len(evs), "delivery").replace("deliverys", "deliveries"))
        text = f"{catalog.SUPPLIERS[sup]['name']}'s {catalog.INGREDIENTS[ing]['name'].lower()} arrives short: {how_often}"
        text += f", about {round(pct)}% missing." if pct is not None else "."
        if kg_lost > 0:
            text += f" So far you paid about Rs {round(kg_lost * price, -1):,.0f} for {kg_lost:.1f} {unit} that never came."
        out.append(Lesson(key=f"short-{sup}-{ing}", text=text + " Weigh it on arrival.", events=evs,
                          weight=kg_lost * price))

    # 4. Waste, by ingredient and weekday.
    waste_by: dict[tuple[str, int], list[MemoryEvent]] = defaultdict(list)
    for e in idx.waste:
        waste_by[(e.data.get("ingredient", "?"), e.day.weekday())].append(e)
    for (ing, wd), evs in waste_by.items():
        if len(evs) < 2 or not known_ingredient(ing):  # "khana phenk diya" names no ingredient
            continue
        last4 = same_weekdays(as_of + timedelta(days=(wd - as_of.weekday()) % 7 or 7), as_of, n=4)
        hit = [d for d in last4 if any(e.day == d for e in evs)]
        amounts = [e.num("qty") for e in evs if e.num("qty") > 0]
        q = mean(amounts) if amounts else 0.0
        price = _any_price(ing)
        info, wd_name = catalog.INGREDIENTS[ing], catalog.WEEKDAY_NAMES[wd]
        how_much = (f", about {q:.1f} {info['unit']} each time (Rs {round(q * price, -1):,.0f})" if q else "")
        if hit:
            text = f"{info['name']} gets thrown away on {wd_name}s: {catalog.of_last(len(hit), len(last4), wd_name)}{how_much}."
        else:
            text = f"{info['name']} was thrown away on {_plural(len(evs), wd_name)} in memory{how_much}{_not_recently(len(last4), wd_name)}."
        out.append(Lesson(key=f"waste-{ing}-{wd}", text=text, events=evs, weight=q * price * len(evs)))

    # 5. Busy nights.
    for kind, label in (("ipl", "IPL match nights"), ("rain", "Rainy evenings")):
        uplift, used = event_uplift(db, idx, kind, as_of)
        if len(used) < 2 or "chicken_biryani" not in uplift:
            continue
        pct = round((uplift["chicken_biryani"] - 1) * 100)
        if pct <= 3:
            continue
        out.append(Lesson(
            key=f"event-{kind}",
            text=f"{label} sell about {pct}% more chicken biryani ({_plural(len(used), 'night')} remembered).",
            events=used, weight=pct * 30,
        ))

    # 6. Rules and price changes.
    for r in idx.rules:
        out.append(Lesson(key=f"rule-{r.event_id}", text=f"Your rule: {r.summary.split(': ', 1)[-1]}",
                          events=[r], weight=1000))
    for p in idx.prices:
        if (as_of - p.day).days <= 28:
            out.append(Lesson(key=f"price-{p.event_id}", text=f"{p.summary} ({catalog.fmt_day(p.day)}).",
                              events=[p], weight=300))

    return sorted(out, key=lambda l: l.weight, reverse=True)


def _any_price(ingredient: str) -> float:
    for s in catalog.SUPPLIERS.values():
        if ingredient in s["prices"]:
            return float(s["prices"][ingredient])
    return 0.0


def supplier_report(db: KitchenDB, idx: Index, code: str, as_of: date) -> dict:
    s = catalog.SUPPLIERS[code]
    rows = [r for r in db.deliveries_between(catalog.HISTORY_START, as_of) if r["supplier"] == code]
    days = sorted({r["day"] for r in rows})
    late = [e for e in idx.late if e.data.get("supplier") == code]
    short = [e for e in idx.short if e.data.get("supplier") == code]
    rules = [e for e in idx.rules if code in (e.data.get("supplier_avoid"), e.data.get("prefer"))]
    prices = [e for e in idx.prices if e.data.get("supplier") == code]
    quality = [e for e in idx.quality if e.data.get("supplier") == code]
    return {
        "code": code,
        "name": s["name"],
        "supplies": [catalog.INGREDIENTS[i]["name"] for i in s["prices"]],
        "deliveries": len(days),
        "late": len(late),
        "short": len(short),
        "quality": len(quality),
        "evidence": evidence(late + short + quality + rules + prices),
    }
