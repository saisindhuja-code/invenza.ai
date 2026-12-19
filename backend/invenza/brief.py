"""The Monday message: last week in plain words and rupees, with the reasons from memory.

All numbers are computed here. An LLM may only re-word them into another language,
and its text is thrown away if it contains a number that is not in the facts.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from statistics import mean

from . import catalog
from .db import KitchenDB, dish_revenue
from .insights import Index, evidence, lost_of, same_weekdays, short_amounts, true_plates
from .llm import LLM, invented_numbers, looks_broken
from .memory import MemoryEvent
from .planner import next_weekday, plan_order

LANGUAGES = {"en": "English", "hinglish": "Hinglish (Hindi in Latin letters, mixed with English, as Indians text)",
             "hi": "Hindi (Devanagari script)", "kn": "Kannada (ಕನ್ನಡ script)"}


def inr(n: float) -> str:
    """Indian-style rupees: Rs 1,33,240 -> '₹1,33,240'; 1 lakh and up -> '₹1.33 lakh'."""
    n = round(n)
    if n >= 100000:
        return f"₹{n / 100000:.2f} lakh"
    s = str(n)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return f"₹{s}"


def _price(ing: str) -> float:
    for s in catalog.SUPPLIERS.values():
        if ing in s["prices"]:
            return float(s["prices"][ing])
    return 0.0


def weekly_facts(db: KitchenDB, events: list[MemoryEvent], week_end: date, as_of: date) -> dict | None:
    start = week_end - timedelta(days=6)
    sales = db.sales_between(start, week_end)
    if not sales:
        return None
    events = [e for e in events if e.day <= as_of]
    idx = Index.build(events)
    week = [e for e in events if start <= e.day <= week_end]

    revenue = sum(dish_revenue(s) for s in sales.values())
    prev = db.sales_between(start - timedelta(days=7), week_end - timedelta(days=7))
    prev_revenue = sum(dish_revenue(s) for s in prev.values()) if len(prev) == 7 else None

    losses: list[dict] = []
    seen_runouts: set[tuple[date, str]] = set()
    for x in (x for x in week if x.kind == "stockout"):
        ing_key = x.data.get("ingredient", "chicken")
        if (x.day, ing_key) in seen_runouts:  # the same run-out told twice is one loss
            continue
        seen_runouts.add((x.day, ing_key))
        e = idx.stockout(x.day, ing_key)
        lost = lost_of(e)  # this run-out only: chicken and paneer on one night are two lines
        money = sum(catalog.DISHES[d]["price"] * n for d, n in lost.items())
        orders = sum(lost.values())
        recent = same_weekdays(e.day + timedelta(days=7), e.day, n=4)
        streak = sum(1 for d in recent if idx.stockout(d, ing_key))
        ing = catalog.INGREDIENTS.get(ing_key, {"name": "Stock"})["name"].lower()
        t = e.data.get("runout_time") or e.time
        head = (f"{inr(money)}: {orders} orders turned away on {catalog.fmt_day(e.day)} because {ing} ran out at {_ampm(t)}."
                if orders else f"{ing.capitalize()} ran out on {catalog.fmt_day(e.day)} at {_ampm(t)}.")
        losses.append({
            "kind": "stockout", "money": money,
            "line": head + (f" This happened on {catalog.of_last(streak, len(recent), catalog.WEEKDAY_NAMES[e.day.weekday()])}."
                            if len(recent) > 1 and streak else ""),
            "evidence": evidence([e]),
        })
    for e in (x for x in week if x.kind == "waste"):
        ing = e.data.get("ingredient", "")
        info = catalog.INGREDIENTS.get(ing, {"unit": "kg", "name": ing or "Food"})
        qty = e.num("qty")
        money = qty * _price(ing)
        # "Khana phenk diya" has no amount: it used to read "₹0: None kg  thrown away".
        line = (f"{inr(money)}: {qty:g} {info['unit']} {info['name'].lower()} thrown away on {catalog.fmt_day(e.day)}."
                if qty > 0 else f"{info['name']} thrown away on {catalog.fmt_day(e.day)} (amount not noted).")
        losses.append({"kind": "waste", "money": money, "line": line, "evidence": evidence([e])})
    short_by: dict[tuple[str, str], list[MemoryEvent]] = defaultdict(list)
    for e in (x for x in week if x.kind == "short_weight"):
        short_by[(e.data.get("supplier", "?"), e.data.get("ingredient", "?"))].append(e)
    for (sup, ing), evs in short_by.items():
        kg = sum(b - r for b, r in (m for m in (short_amounts(e) for e in evs) if m))
        money = kg * catalog.SUPPLIERS.get(sup, {"prices": {}})["prices"].get(ing, _price(ing))
        name = catalog.SUPPLIERS.get(sup, {"short": "a supplier"})["short"]
        info = catalog.INGREDIENTS.get(ing, {"unit": "kg", "name": "stock"})
        count = f"{len(evs)} short {'delivery' if len(evs) == 1 else 'deliveries'}"
        line = (f"{inr(money)}: you paid {name} for {kg:.1f} {info['unit']} {info['name'].lower()} you never got ({count})."
                if kg > 0 else f"{info['name'].capitalize()} from {name} came short ({count}, amounts not noted).")
        losses.append({"kind": "short", "money": money, "line": line, "evidence": evidence(evs)})
    losses.sort(key=lambda l: l["money"], reverse=True)

    late = [e for e in week if e.kind == "late_delivery"]
    late_lines = [f"{catalog.SUPPLIERS.get(e.data.get('supplier'), {'short': 'A supplier'})['short']} was "
                  + (f"{int(e.num('minutes_late'))} minutes late" if e.num("minutes_late") > 0 else "late")
                  + f" on {catalog.fmt_day(e.day)}." for e in late]

    # Best night: highest takings, and why if memory knows.
    best_day = max(sales, key=lambda d: dish_revenue(sales[d]))
    best_rev = dish_revenue(sales[best_day])
    best = {"day": catalog.fmt_day(best_day), "money": best_rev, "line": f"{catalog.fmt_day(best_day)}, {inr(best_rev)}."}
    ev_night = idx.event_nights.get(best_day)
    if ev_night:
        normal = same_weekdays(best_day + timedelta(days=7 * 4), as_of, n=4, skip=set(idx.event_nights))
        normal = [d for d in normal if d != best_day and db.sales_on(d)]
        if normal:
            base = mean(true_plates(db, idx, d)["chicken_biryani"] for d in normal)
            pct = round((sales[best_day].get("chicken_biryani", 0) / base - 1) * 100) if base else 0
            label = "IPL match night" if ev_night.data.get("event") == "ipl" else "rainy evening"
            best["line"] = (f"{catalog.fmt_day(best_day)} ({label}), {inr(best_rev)}. Chicken biryani sold "
                            f"{pct}% more than a normal {catalog.WEEKDAY_NAMES[best_day.weekday()]}.")
        best["evidence"] = evidence([ev_night])

    # One action: the order for the next day that lost the most.
    worst = next((l for l in losses if l["kind"] == "stockout"), None)
    target_wd = date.fromisoformat(worst["evidence"][0]["date"]).weekday() if worst else 4
    target = next_weekday(as_of, target_wd)
    plan = plan_order(db, events, target, as_of)
    action = plan["headline"]

    total_lost = sum(l["money"] for l in losses)
    return {
        "week_start": start.isoformat(),
        "week_end": week_end.isoformat(),
        "label": f"{catalog.fmt_day(start)} to {catalog.fmt_day(week_end)}",
        "revenue": revenue,
        "revenue_text": inr(revenue),
        "prev_revenue": prev_revenue,
        "change_text": _change(revenue, prev_revenue),
        "total_lost": total_lost,
        "total_lost_text": inr(total_lost),
        "losses": losses,
        "late": late_lines,
        "best": best,
        "action": action,
        "action_target": plan["target_label"],
    }


def _ampm(hhmm: str) -> str:
    try:
        h, m = (int(x) for x in hhmm.split(":"))
    except ValueError:
        return hhmm
    suffix = "pm" if h >= 12 else "am"
    return f"{h - 12 if h > 12 else h}:{m:02d}{suffix}"


def _change(now: float, before: float | None) -> str:
    if not before:
        return ""
    diff = now - before
    if abs(diff) < 500:
        return "about the same as the week before"
    return f"{inr(abs(diff))} {'more' if diff > 0 else 'less'} than the week before"


def template_en(f: dict) -> str:
    lines = [f"Last week ({f['label']}) you made about {f['revenue_text']} from your 5 main dishes"
             + (f", {f['change_text']}." if f["change_text"] else ".")]
    if f["losses"]:
        lines.append(f"You lost about {f['total_lost_text']}:")
        lines += [f"- {l['line']}" for l in f["losses"][:4]]
    else:
        lines.append("Nothing was lost to run-outs, waste or short deliveries that I know of.")
    lines += [f"- {l}" for l in f["late"][:2]]
    lines.append(f"Best night: {f['best']['line']}")
    lines.append(f"Do this week: {f['action']}")
    return "\n".join(lines)


def template_hinglish(f: dict) -> str:
    lines = [f"Pichhle hafte ({f['label']}) aapne 5 main dishes se lagbhag {f['revenue_text']} kamaye"
             + (f" ({f['change_text']})." if f["change_text"] else ".")]
    if f["losses"]:
        lines.append(f"Lagbhag {f['total_lost_text']} ka nuksaan hua:")
        lines += [f"- {l['line']}" for l in f["losses"][:4]]
    lines += [f"- {l}" for l in f["late"][:2]]
    lines.append(f"Sabse achhi raat: {f['best']['line']}")
    lines.append(f"Is hafte yeh karein: {f['action']}")
    return "\n".join(lines)


async def write_brief(f: dict, lang: str, llm: LLM) -> dict:
    """Return the brief text. The LLM may re-word it; the numbers must survive untouched."""
    base = template_hinglish(f) if lang == "hinglish" else template_en(f)
    if lang == "en":
        return {"text": base, "written_by": "template", "note": None}  # already plain English
    if not llm.enabled or lang not in LANGUAGES:
        note = None if lang in ("en", "hinglish") else "Other languages need the AI (GROQ_API_KEY); showing English."
        return {"text": base, "written_by": "template", "note": note}

    facts = template_en(f)
    prompt = (
        f"Rewrite this weekly report as a short WhatsApp message to Ravi, the restaurant owner, in "
        f"{LANGUAGES[lang]}. Rules: keep every number exactly as written, with the same digits and the "
        f"same ₹ format. Do not add any number, percentage or date that is not in the report. Keep the "
        f"order: money made, losses with their reasons, best night, then the one action. At most 8 short "
        f"lines. No greeting longer than 3 words.\n\nREPORT:\n{facts}"
    )
    messages = [{"role": "user", "content": prompt}]
    first_bad: set[str] = set()
    for attempt in range(2):
        try:
            msg = await llm.complete(messages, temperature=0.3 if attempt == 0 else 0)
            text = (msg.content or "").strip()
        except Exception as err:  # noqa: BLE001
            return {"text": base, "written_by": "template",
                    "note": f"AI unavailable ({type(err).__name__}); showing the template."}
        bad = invented_numbers(text, facts)
        right_script = _in_script(text, lang)
        broken = looks_broken(text)
        if text and not bad and right_script and not broken:
            note = (f"Checked: the AI's first draft had a wrong number ({_show(first_bad)}), so it was asked "
                    f"to fix it." if first_bad else None)
            return {"text": text, "written_by": "llm", "note": note}
        first_bad = first_bad or bad
        # Tell the model exactly what was wrong and let it try once more.
        problems = []
        if bad:
            problems.append(f"These numbers are not in the report: {_show(bad)}. Copy every number from the "
                            f"report exactly, digit for digit.")
        if not right_script:
            problems.append(f"You wrote in English. Write it in {LANGUAGES[lang]}.")
        if broken:
            problems.append("Your message repeated itself. Say each thing once, in at most 8 short lines.")
        messages += [{"role": "assistant", "content": text[:1500]},
                     {"role": "user", "content": " ".join(problems) + " Send the whole message again."}]
    if bad:
        note = f"The AI's version changed numbers ({_show(bad)}) twice, so it was rejected."
    elif broken:
        note = "The AI's version came out garbled twice, so it was rejected."
    else:
        note = f"The AI could not write it in {LANGUAGES[lang].split(' (')[0]}; showing English."
    return {"text": base, "written_by": "template", "note": note}


# Languages with their own script: a reply in that language must mostly use it.
_SCRIPTS = {"hi": (0x0900, 0x097F), "kn": (0x0C80, 0x0CFF)}


def _in_script(text: str, lang: str) -> bool:
    if lang not in _SCRIPTS:
        return True
    lo, hi = _SCRIPTS[lang]
    letters = [c for c in text if c.isalpha()]
    native = sum(1 for c in letters if lo <= ord(c) <= hi)
    return bool(letters) and native / len(letters) >= 0.4


def _show(nums: set[str]) -> str:
    return ", ".join(sorted(nums)) or "none"
