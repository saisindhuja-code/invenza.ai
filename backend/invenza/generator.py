"""Nine weeks of made-up history for Ravi's Biryani House (16 Mar - 17 May 2026).

The patterns hidden in it are what the agent has to discover from memory:

- Fridays are busy, but Ravi orders the usual 8kg of chicken, so it runs out
  and orders are turned away. The POS only sees the plates that were sold.
- Royal Chicken Centre is late on Friday mornings, until Ravi makes a rule.
- Sai Krishna Dairy's paneer often arrives 10-15% short.
- Paneer bought for the week is thrown away on Fridays.
- IPL match nights sell about 40% more chicken biryani.

The week of 13-19 April matches the sample week in the explainer doc exactly.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import catalog
from .memory import MemoryEvent

SEED = 42

IPL_NIGHTS = {
    date(2026, 3, 28), date(2026, 4, 2), date(2026, 4, 7), date(2026, 4, 15), date(2026, 4, 21),
    date(2026, 4, 26), date(2026, 5, 1), date(2026, 5, 6), date(2026, 5, 12), date(2026, 5, 16),
}
RAIN_EVENINGS = {date(2026, 4, 16), date(2026, 4, 29), date(2026, 5, 5), date(2026, 5, 13)}
RULE_DAY = date(2026, 4, 18)
ONION_HIKE_DAY = date(2026, 5, 4)

DISH_ORDER = list(catalog.DISHES)  # chicken_biryani, mutton_biryani, veg_biryani, paneer_butter_masala, chicken_65
BASE_PLATES = {"chicken_biryani": 23, "mutton_biryani": 6, "veg_biryani": 10,
               "paneer_butter_masala": 9, "chicken_65": 9}
DAY_FACTOR = [1.0, 0.95, 1.0, 1.0, 1.5, 1.35, 1.45]
DISH_DAY_FACTOR = {("paneer_butter_masala", 4): 0.8 / 1.5}  # people skip paneer on Fridays
IPL_UPLIFT = {"chicken_biryani": 1.4, "chicken_65": 1.35, "mutton_biryani": 1.15}
RAIN_UPLIFT = {"chicken_biryani": 1.1, "mutton_biryani": 1.1, "veg_biryani": 1.1}

# The explainer doc's sample week, plates sold in DISH_ORDER.
DOC_WEEK_SALES = {
    date(2026, 4, 13): (24, 6, 10, 9, 10),
    date(2026, 4, 14): (22, 5, 11, 8, 9),
    date(2026, 4, 15): (34, 8, 12, 9, 14),
    date(2026, 4, 16): (27, 6, 13, 10, 11),
    date(2026, 4, 17): (26, 9, 14, 7, 8),
    date(2026, 4, 18): (32, 11, 15, 12, 10),
    date(2026, 4, 19): (34, 12, 16, 13, 11),
}

CHICKEN_ORDER_OVERRIDES = {date(2026, 4, 3): 13.0, date(2026, 5, 8): 13.0, date(2026, 4, 16): 9.0}
ROYAL_LATE = {date(2026, 3, 20): "09:20", date(2026, 4, 3): "09:35", date(2026, 4, 10): "10:05",
              date(2026, 4, 17): "09:50", date(2026, 5, 5): "08:40"}
PANEER_WASTE = {date(2026, 3, 20): 1.5, date(2026, 3, 27): 2.0, date(2026, 4, 10): 1.5,
                date(2026, 4, 17): 2.0, date(2026, 4, 24): 1.8, date(2026, 5, 8): 1.5,
                date(2026, 5, 15): 2.0}
# Quality complaints: supplier, ingredient, time, who, message, summary, extra data.
QUALITY_ISSUES = {
    date(2026, 4, 7): ("B", "chicken", "10:10", "Manju (kitchen)",
                       "Royal ka chicken aaj thoda smell kar raha tha, 1 kg wapas bheja.",
                       "Royal Chicken Centre's chicken smelled off; 1 kg was sent back.", {"rejected_kg": "1"}),
    date(2026, 4, 22): ("C", "paneer", "10:20", "Manju (kitchen)",
                        "Paneer thoda khatta tha, chef ne use nahi kiya.",
                        "Sai Krishna Dairy's paneer was sour; the chef didn't use it.", {}),
    date(2026, 5, 12): ("B", "chicken", "09:30", "Manju (kitchen)",
                        "Royal chicken mein bahut paani aur fat tha, quality theek nahi.",
                        "Royal Chicken Centre's chicken was watery and fatty; poor quality.", {}),
}
CHICKEN_DISHES = ("chicken_biryani", "chicken_65")


@dataclass
class History:
    sales: list[tuple[date, str, int]] = field(default_factory=list)
    hourly: list[tuple[date, int, str, int]] = field(default_factory=list)
    # (day, supplier, ingredient, billed_qty, price, received_qty, arrived)
    deliveries: list[tuple] = field(default_factory=list)
    events: list[MemoryEvent] = field(default_factory=list)


def hour_weights(day: date) -> dict[int, float]:
    """How one day's plates spread over the opening hours."""
    w = {h: float(v) for h, v in catalog.HOUR_WEIGHTS.items()}
    wd = day.weekday()
    if wd >= 5:  # weekends: bigger lunches
        for h in (12, 13, 14):
            w[h] *= 1.25
    if wd == 4:  # Friday nights run late
        for h in (20, 21, 22):
            w[h] *= 1.2
    if day in IPL_NIGHTS:  # match starts 7:30pm
        for h in range(19, 24):
            w[h] *= 1.35
    if day in RAIN_EVENINGS:  # delivery orders in the evening
        for h in range(18, 22):
            w[h] *= 1.25
    total = sum(w.values())
    return {h: v / total for h, v in w.items()}


def split_hours(day: date, plates: int, runout: str | None = None) -> dict[int, int]:
    """Spread a day's plates over the hours, stopping at the run-out time if there was one.

    Whole plates, and they always add up to the day's total."""
    w = hour_weights(day)
    if runout:
        rh, rm = (int(x) for x in runout.split(":"))
        w = {h: (v if h < rh else v * rm / 60 if h == rh else 0.0) for h, v in w.items()}
    total = sum(w.values()) or 1.0
    raw = {h: plates * v / total for h, v in w.items()}
    out = {h: math.floor(x) for h, x in raw.items()}
    left = plates - sum(out.values())
    for h in sorted(raw, key=lambda h: (raw[h] - out[h], -h), reverse=True)[:left]:
        out[h] += 1
    return out


def _arrival(due: str, minutes_early: int) -> str:
    h, m = (int(x) for x in due.split(":"))
    t = h * 60 + m - minutes_early
    return f"{t // 60:02d}:{t % 60:02d}"


def chicken_ordered(day: date) -> float:
    if day in CHICKEN_ORDER_OVERRIDES:
        return CHICKEN_ORDER_OVERRIDES[day]
    wd = day.weekday()
    if day in IPL_NIGHTS:
        return 16.0 if wd >= 5 else 12.0
    if day in RAIN_EVENINGS:
        return 9.0
    return {5: 11.0, 6: 12.0}.get(wd, 8.0)


def chicken_supplier(day: date) -> str:
    return "A" if day.weekday() == 4 and day >= RULE_DAY else "B"


def hm12(hhmm: str) -> str:
    h, m = (int(x) for x in hhmm.split(":"))
    return f"{h - 12 if h > 12 else h}:{m:02d}"


def _minutes_late(due: str, arrived: str) -> int:
    dh, dm = (int(x) for x in due.split(":"))
    ah, am = (int(x) for x in arrived.split(":"))
    return (ah * 60 + am) - (dh * 60 + dm)


class _Events:
    def __init__(self) -> None:
        self.items: list[MemoryEvent] = []

    def add(self, day: date, kind: str, time: str, author: str, note: str, summary: str, **data) -> None:
        seq = sum(1 for e in self.items if e.day == day and e.kind == kind) + 1
        self.items.append(MemoryEvent(
            event_id=f"{day.isoformat()}-{kind}-{seq}", day=day, kind=kind, note=note,
            summary=summary, author=author, time=time, data={k: str(v) for k, v in data.items()},
        ))


def _true_plates(day: date, rng: random.Random) -> dict[str, int]:
    wd = day.weekday()
    out = {}
    for dish in DISH_ORDER:
        n = BASE_PLATES[dish] * DAY_FACTOR[wd] * DISH_DAY_FACTOR.get((dish, wd), 1.0)
        if day in IPL_NIGHTS:
            n *= IPL_UPLIFT.get(dish, 1.0)
        if day in RAIN_EVENINGS:
            n *= RAIN_UPLIFT.get(dish, 1.0)
        out[dish] = round(n * rng.uniform(0.96, 1.04))
    return out


def generate() -> History:
    rng = random.Random(SEED)
    h = History()
    ev = _Events()
    stock_note = 0
    late_count = 0

    day = catalog.HISTORY_START
    while day <= catalog.HISTORY_END:
        wd = day.weekday()
        wdname = catalog.WEEKDAY_NAMES[wd]
        forced = DOC_WEEK_SALES.get(day)
        true = _true_plates(day, rng)  # always draw, so the random stream stays stable
        ordered = chicken_ordered(day)
        lost = {"chicken_biryani": 0, "chicken_65": 0}
        runout = None

        if forced:
            sold = dict(zip(DISH_ORDER, forced))
            if day == date(2026, 4, 17):
                lost["chicken_biryani"], runout = 14, "20:40"
        else:
            sold = dict(true)
            need = true["chicken_biryani"] * 0.25 + true["chicken_65"] * 0.20
            if need > ordered + 0.05:
                f = ordered / need
                sold["chicken_biryani"] = math.floor(true["chicken_biryani"] * f)
                sold["chicken_65"] = math.floor(true["chicken_65"] * f)
                lost["chicken_biryani"] = true["chicken_biryani"] - sold["chicken_biryani"]
                lost["chicken_65"] = true["chicken_65"] - sold["chicken_65"]
                minutes = round((12 * 60 + 11.5 * 60 * f ** 0.8) / 5) * 5
                runout = f"{minutes // 60:02d}:{minutes % 60:02d}"

        h.sales += [(day, dish, sold[dish]) for dish in DISH_ORDER]
        for dish in DISH_ORDER:
            cut = runout if dish in CHICKEN_DISHES else None
            h.hourly += [(day, hr, dish, n) for hr, n in split_hours(day, sold[dish], cut).items() if n]

        # -- deliveries (what the bills say, and when they came) ----------
        sup = chicken_supplier(day)
        chicken_arrived = ROYAL_LATE[day] if (day in ROYAL_LATE and sup == "B") else _arrival("08:00", 10)
        h.deliveries.append((day, sup, "chicken", ordered, catalog.SUPPLIERS[sup]["prices"]["chicken"],
                             ordered, chicken_arrived))
        mutton = 3.0 if wd >= 5 else 2.0
        h.deliveries.append((day, "A", "mutton", mutton, 750, mutton, _arrival("08:00", 5)))
        onion_price = 46 if day >= ONION_HIKE_DAY else 38
        veg_time = _arrival("07:30", 5)
        h.deliveries += [(day, "D", "onion", 4.0, onion_price, 4.0, veg_time),
                         (day, "D", "tomato", 1.5, 32, 1.5, veg_time),
                         (day, "D", "mixed_veg", 1.5, 45, 1.5, veg_time)]

        # -- kitchen messages (what memory hears) -------------------------
        if day in ROYAL_LATE and sup == "B":
            arrived = ROYAL_LATE[day]
            late_count += 1
            note = (f"Royal Chicken aaj late aaya, {arrived} pe." if late_count == 1 else
                    f"Royal Chicken wala phir late aaya, {hm12(arrived)} pe. Lunch prep late ho gaya.")
            ev.add(day, "late_delivery", arrived, "Ravi (owner)", note,
                   f"Royal Chicken Centre delivered chicken at {arrived}, "
                   f"{_minutes_late('08:00', arrived)} minutes late (due 08:00).",
                   supplier="B", ingredient="chicken", due="08:00", arrived=arrived,
                   minutes_late=_minutes_late("08:00", arrived))

        if wd in (0, 2, 4):
            if day == date(2026, 4, 17):
                received = 2.6
            elif rng.random() < 0.55:
                received = round(3.0 * (1 - rng.uniform(0.10, 0.15)), 1)
            else:
                received = 3.0
            dairy_time = _arrival("09:00", 10)  # dairy comes Mon, Wed, Fri
            h.deliveries += [(day, "C", "paneer", 3.0, 400, received, dairy_time),
                             (day, "C", "curd", 5.0, 60, 5.0, dairy_time),
                             (day, "C", "cream", 1.0, 220, 1.0, dairy_time)]
            if received < 3.0:
                pct = round((3.0 - received) / 3.0 * 100)
                ev.add(day, "short_weight", "10:15", "Manju (kitchen)",
                       f"Paneer weigh kiya, {received:g} kg hi hai, bill pe 3 kg likha hai.",
                       f"Sai Krishna Dairy billed 3 kg paneer but only {received:g} kg arrived ({pct}% short).",
                       supplier="C", ingredient="paneer", billed_kg="3.0", received_kg=f"{received:g}")

        if day in IPL_NIGHTS:
            cb, c65 = sold["chicken_biryani"], sold["chicken_65"]
            note = ("Aaj match tha, 34 chicken biryani gaye. Normal Wednesday se bahut zyada."
                    if day == date(2026, 4, 15) else rng.choice([
                        f"Aaj match tha, {cb} chicken biryani gaye. Normal {wdname} se bahut zyada.",
                        f"Match night, {cb} biryani aur {c65} Chicken 65 bik gaye.",
                        f"IPL ki wajah se full rush tha, {cb} chicken biryani gaye.",
                    ]))
            ev.add(day, "event_demand", "23:10", "Ravi (owner)", note,
                   f"IPL match night: {cb} chicken biryani and {c65} Chicken 65 sold.",
                   event="ipl", plates_chicken_biryani=cb, plates_chicken_65=c65)

        if day in RAIN_EVENINGS:
            note = ("Baarish shuru 6 baje se, delivery orders zyada aa rahe hain."
                    if day == date(2026, 4, 16) else "Baarish ho rahi hai, delivery orders zyada aa rahe hain.")
            ev.add(day, "event_demand", "18:30", "Manju (kitchen)", note,
                   "Heavy rain in the evening; more delivery orders than usual.", event="rain")

        if runout:
            stock_note += 1
            lcb, l65 = lost["chicken_biryani"], lost["chicken_65"]
            t12 = hm12(runout)
            if day == date(2026, 4, 17):
                note = "Chicken khatam, 8:40 pe. Around 14 biryani orders mana karne pade."
            else:
                note = rng.choice([
                    f"Chicken khatam, {t12} pe. Around {lcb} biryani orders mana karne pade.",
                    f"Chicken {t12} baje khatam ho gaya. {lcb} biryani aur {l65} Chicken 65 cancel karne pade.",
                    f"Sir chicken khatam {t12} pe, {lcb + l65} orders mana kiye ({lcb} biryani, {l65} Chicken 65).",
                ])
            extra = f" and {l65} Chicken 65" if l65 else ""
            ev.add(day, "stockout", runout, "Manju (kitchen)", note,
                   f"Chicken ran out at {t12}pm; about {lcb} chicken biryani{extra} orders turned away "
                   f"({ordered:g} kg had been ordered).",
                   ingredient="chicken", runout_time=runout, lost_chicken_biryani=lcb, lost_chicken_65=l65,
                   ordered_kg=f"{ordered:g}")

        if day in PANEER_WASTE:
            q = PANEER_WASTE[day]
            ev.add(day, "waste", "23:05", "Manju (kitchen)", f"{q:g} kg paneer kharab ho gaya, phenk diya.",
                   f"{q:g} kg paneer thrown away (spoiled).", ingredient="paneer", qty=f"{q:g}", reason="spoiled")
        if day == date(2026, 3, 30):
            ev.add(day, "waste", "22:50", "Manju (kitchen)", "Cream ka dabba kharab nikla, 0.5 litre phenk diya.",
                   "0.5 L cream thrown away (spoiled).", ingredient="cream", qty="0.5", reason="spoiled")
        if day == date(2026, 5, 11):
            ev.add(day, "waste", "22:40", "Manju (kitchen)", "Garmi mein tamatar sad gaye, 1.5 kg phenk diye.",
                   "1.5 kg tomato thrown away (rotted in the heat).", ingredient="tomato", qty="1.5", reason="heat")

        if day == ONION_HIKE_DAY:
            ev.add(day, "price_change", "09:00", "Ravi (owner)", "Fresh Farm ne pyaz ka rate badha diya, 38 se 46.",
                   "Fresh Farm Traders raised the onion price from Rs 38 to Rs 46 per kg.",
                   supplier="D", ingredient="onion", old_price="38", new_price="46")

        if day == RULE_DAY:
            ev.add(day, "rule", "10:30", "Ravi (owner)", "Friday ko Royal se chicken mat lena. Sri Lakshmi se hi lo.",
                   "Owner's rule: on Fridays, buy chicken from Sri Lakshmi Poultry, not Royal Chicken Centre.",
                   supplier_avoid="B", prefer="A", ingredient="chicken", weekday="Fri")

        if day in QUALITY_ISSUES:
            s, ing, t, who, note, summary, extra = QUALITY_ISSUES[day]
            ev.add(day, "quality", t, who, note, summary, supplier=s, ingredient=ing, **extra)

        if wd == 6:  # Sunday night: the POS week in numbers, so memory also learns from sales
            _weekly_digest(ev, h, day)

        day += timedelta(days=1)

    h.events = sorted(ev.items, key=lambda e: (e.day, e.time))
    return h


def _weekly_digest(ev: _Events, h: History, sunday: date) -> None:
    """A plain summary of the week's sales (no money), saved to memory like a kitchen message."""
    start = sunday - timedelta(days=6)
    week = [(d, dish, n) for d, dish, n in h.sales if start <= d <= sunday]
    hours = [(d, hr, dish, n) for d, hr, dish, n in h.hourly if start <= d <= sunday]
    plates = sum(n for *_, n in week)
    by_dish: dict[str, int] = {}
    for _, dish, n in week:
        by_dish[dish] = by_dish.get(dish, 0) + n
    by_day: dict[date, int] = {}
    for d, _, n in week:
        by_day[d] = by_day.get(d, 0) + n
    by_slot: dict[tuple[date, int], int] = {}
    for d, hr, _, n in hours:
        by_slot[(d, hr)] = by_slot.get((d, hr), 0) + n
    top = max(by_dish, key=by_dish.get)
    low = min(by_dish, key=by_dish.get)
    busy_day = max(by_day, key=by_day.get)
    (peak_d, peak_h), peak_n = max(by_slot.items(), key=lambda kv: kv[1])
    chicken = sum(n * catalog.DISHES[dish]["recipe"].get("chicken", 0) for _, dish, n in week)
    text = (f"POS weekly summary, {catalog.fmt_day(start)} to {catalog.fmt_day(sunday)}: {plates} plates sold. "
            f"Top dish: {catalog.DISHES[top]['name']} ({by_dish[top]} plates); slowest: "
            f"{catalog.DISHES[low]['name']} ({by_dish[low]}). Busiest day: {catalog.WEEKDAY_NAMES[busy_day.weekday()]} "
            f"({by_day[busy_day]} plates). Busiest hour: {catalog.WEEKDAY_NAMES[peak_d.weekday()]} "
            f"{catalog.fmt_hour(peak_h)} ({peak_n} plates). Chicken used: {chicken:.1f} kg.")
    ev.add(sunday, "sales_digest", "23:59", "POS (auto)", text, text, plates=plates, top_dish=top,
           busiest_day=catalog.WEEKDAYS[busy_day.weekday()], peak_hour=peak_h, chicken_kg=f"{chicken:.1f}")
