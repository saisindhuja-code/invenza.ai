"""Turn a kitchen message ("Chicken khatam 8:40 pe, 12 biryani orders mana kiye") into a MemoryEvent.

A rule-based parser handles English and Hinglish offline. With Groq, the LLM
extracts the details instead, and the parser fills anything it missed.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import date

from . import catalog
from .llm import LLM
from .memory import MemoryEvent

KINDS = ["stockout", "waste", "late_delivery", "short_weight", "quality", "price_change", "event_demand", "rule", "note"]

_WEEKDAY_WORDS = {
    "monday": "Mon", "mon": "Mon", "somvar": "Mon", "tuesday": "Tue", "tue": "Tue", "mangalvar": "Tue",
    "wednesday": "Wed", "wed": "Wed", "budhvar": "Wed", "thursday": "Thu", "thu": "Thu", "guruvar": "Thu",
    "friday": "Fri", "fri": "Fri", "shukravar": "Fri", "saturday": "Sat", "sat": "Sat", "shanivar": "Sat",
    "sunday": "Sun", "sun": "Sun", "ravivar": "Sun",
}

_KIND_WORDS = [
    ("rule", ["mat lena", "mat lo", "mat le", "don't buy", "dont buy", "do not buy", "never buy", "stop buying",
              "na lena", "nahi lena", "se hi lo", "only buy", "always buy"]),
    ("stockout", ["khatam", "ran out", "run out", "finish", "out of stock", "sold out"]),
    ("quality", ["smell", "badbu", "quality", "wapas", "returned", "sent back", "khatta", "sour", "stale", "baasi",
                 "fatty", "paani", "watery", "not fresh", "rejected"]),
    ("waste", ["phenk", "thrown", "threw", "throw", "waste", "wastage", "kharab", "spoil", "spoilt", "sad gay",
               "rotten", "expired"]),
    ("short_weight", ["short", "kam aaya", "kam hai", "kam tha", "bill pe", "weigh", "underweight", "weight kam",
                      "kam weight", "less weight"]),
    ("late_delivery", ["late", "der se", "der ho", "delay"]),
    ("price_change", ["rate", "price", "mehnga", "badha", "badh gaya", "costlier", "increased"]),
    ("event_demand", ["match", "ipl", "baarish", "barish", "rain", "festival", "rush"]),
]

# Whole words only, with common English/Hinglish endings ("delayed", "matches", "raining", "phenka").
# Plain substring matching used to file "30 plates" as a late delivery ("p-late-s"), "multiple" as an
# IPL night ("mult-ipl-e"), "training" as rain, "separate" as a price change and "order se" as late.
_SUFFIX = r"(?:s|es|ed|d|ing|ya|ye|yi|y|a|e|i)?"
_KIND_RES = [(kind, re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")" + _SUFFIX + r"\b"))
             for kind, words in _KIND_WORDS]
# "3 kg hi hai" (only 3 kg came) is a short delivery; "sab theek hi hai" (all fine) is not.
_ONLY_QTY = re.compile(r"\d+(?:\.\d+)?\s*(?:kg|kilo|kgs|l|litre|liter)?\s+(?:hi|he|only)\s+(?:hai|tha|aaya|aya|came)\b")


def _find_supplier(text: str) -> list[str]:
    low = text.lower()
    hits = []
    for alias in sorted(catalog.SUPPLIER_ALIASES, key=len, reverse=True):
        m = re.search(r"\b" + re.escape(alias) + r"(?:'s|s)?\b", low)  # whole words: "royalty" is not Royal
        if m and catalog.SUPPLIER_ALIASES[alias] not in [c for _, c in hits]:
            hits.append((m.start(), catalog.SUPPLIER_ALIASES[alias]))
    return [c for _, c in sorted(hits)]


def _find_ingredient(text: str) -> str | None:
    for w in re.findall(r"[a-zA-Z]+", text.lower()):
        if w in catalog.INGREDIENT_ALIASES:
            return catalog.INGREDIENT_ALIASES[w]
    return None


def _find_weekday(text: str) -> str | None:
    for w in re.findall(r"[a-zA-Z]+", text.lower()):
        if w in _WEEKDAY_WORDS:
            return _WEEKDAY_WORDS[w]
    return None


def _find_time(text: str, evening: bool = False) -> str | None:
    """'8:40' -> '20:40' when the event happens in the evening (a run-out); '9:50' stays a morning time."""
    m = re.search(r"\b(\d{1,2})[:.](\d{2})\s*(am|pm)?", text.lower())
    if not m:
        return None
    h, mi, ampm = int(m.group(1)), int(m.group(2)), m.group(3)
    if ampm == "pm" and h < 12:
        h += 12
    elif ampm == "am" and h == 12:
        h = 0
    elif ampm is None and evening and 1 <= h <= 11:
        h += 12
    return f"{h:02d}:{mi:02d}"


def _kg(text: str) -> list[float]:
    return [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*(?:kg|kilo|litre|liter|l\b)", text.lower())]


def detect_kind(text: str) -> str:
    low = text.lower()
    for kind, pattern in _KIND_RES:
        if pattern.search(low) or (kind == "short_weight" and _ONLY_QTY.search(low)):
            return kind
    return "note"


def parse_note(text: str, day: date, author: str = "Ravi (owner)", time: str = "") -> MemoryEvent:
    kind = detect_kind(text)
    sups = _find_supplier(text)
    ing = _find_ingredient(text)
    data: dict[str, str] = {}

    if kind == "rule":
        wd = _find_weekday(text) or "any"
        avoid = sups[0] if sups else None
        prefer = sups[1] if len(sups) > 1 else None
        low = text.lower()
        if avoid and ("se hi lo" in low or "only buy" in low or "always buy" in low) and len(sups) == 1:
            avoid, prefer = None, sups[0]
        if avoid:
            data["supplier_avoid"] = avoid
        if prefer:
            data["prefer"] = prefer
        data["weekday"] = wd
        data["ingredient"] = ing or "any"
    elif kind == "stockout":
        data["ingredient"] = ing or "chicken"
        t = _find_time(text, evening=True)
        if t:
            data["runout_time"] = t
        nums = re.findall(r"(\d+)\s*(biryani|orders?|chicken 65|c65)", text.lower())
        cb = sum(int(n) for n, w in nums if w == "biryani")
        c65 = sum(int(n) for n, w in nums if w in ("chicken 65", "c65"))
        orders = sum(int(n) for n, w in nums if w.startswith("order"))
        if not cb and orders:
            cb = orders
        if cb:
            data["lost_chicken_biryani"] = str(cb)
        if c65:
            data["lost_chicken_65"] = str(c65)
    elif kind == "waste":
        q = _kg(text)
        data["ingredient"] = ing or "unknown"
        if q:
            data["qty"] = f"{q[0]:g}"
    elif kind == "short_weight":
        q = _kg(text) or [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)", text)]
        data["ingredient"] = ing or "paneer"
        if sups:
            data["supplier"] = sups[0]
        elif data["ingredient"] in catalog.SUPPLIERS["C"]["prices"]:
            data["supplier"] = "C"
        if len(q) >= 2:
            received, billed = min(q[:2]), max(q[:2])
            data["billed_kg"], data["received_kg"] = f"{billed:g}", f"{received:g}"
    elif kind == "late_delivery":
        if sups:
            data["supplier"] = sups[0]
        data["ingredient"] = ing or (next(iter(catalog.SUPPLIERS[sups[0]]["prices"])) if sups else "unknown")
        t = _find_time(text)  # deliveries come in the morning: "9:50" means 09:50
        if t and sups:
            h, m = (int(x) for x in t.split(":"))
            due = catalog.SUPPLIERS[sups[0]]["due"]
            dh, dm = (int(x) for x in due.split(":"))
            data.update({"arrived": t, "due": due, "minutes_late": str(max(0, h * 60 + m - dh * 60 - dm))})
    elif kind == "price_change":
        nums = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)", text)]
        if sups:
            data["supplier"] = sups[0]
        elif ing and len(catalog.supplier_for(ing)) == 1:  # paneer only comes from one place
            data["supplier"] = catalog.supplier_for(ing)[0]
        if ing:
            data["ingredient"] = ing
        if len(nums) >= 2:
            data["old_price"], data["new_price"] = f"{nums[0]:g}", f"{nums[1]:g}"
    elif kind == "quality":
        if sups:
            data["supplier"] = sups[0]
        if ing:
            data["ingredient"] = ing
            if not sups and len(catalog.supplier_for(ing)) == 1:
                data["supplier"] = catalog.supplier_for(ing)[0]
        q = _kg(text)
        if q:
            data["rejected_kg"] = f"{q[0]:g}"
    elif kind == "event_demand":
        low = text.lower()
        data["event"] = "ipl" if ("match" in low or "ipl" in low) else ("rain" if ("baarish" in low or "barish" in low or "rain" in low) else "busy")

    summary = describe(kind, data, text)  # the same wording a checked or edited note gets
    return MemoryEvent(
        event_id=f"{day.isoformat()}-{kind}-live-{uuid.uuid4().hex[:6]}",
        day=day, kind=kind, note=text.strip(), summary=summary, author=author, time=time, data=data,
    )


# -- the shape of each kind of note -------------------------------------------------------------
# What each kind of note may hold. The check-before-save card, the edit form and the server's own
# check all use this one list, so a note can't be saved with a detail the planner can't read.

KIND_LABELS = {
    "stockout": "Ran out", "waste": "Thrown away", "late_delivery": "Late delivery",
    "short_weight": "Short delivery", "quality": "Bad quality", "price_change": "Price change",
    "event_demand": "Busy night", "rule": "Buying rule", "note": "Just a note",
}
EVENTS = {"ipl": "IPL match", "rain": "Rain", "festival": "Festival", "busy": "Busy night"}

NOTE_FIELDS: dict[str, list[tuple[str, str, str]]] = {   # kind -> (key, label, type)
    "stockout": [("ingredient", "What ran out", "ingredient"), ("runout_time", "At", "time")]
                + [(f"lost_{d}", f"{v['name']} orders turned away", "count") for d, v in catalog.DISHES.items()],
    "waste": [("ingredient", "What", "ingredient"), ("qty", "How much", "number")],
    "short_weight": [("supplier", "Supplier", "supplier"), ("ingredient", "Item", "ingredient"),
                     ("billed_kg", "On the bill", "number"), ("received_kg", "Weighed here", "number")],
    "late_delivery": [("supplier", "Supplier", "supplier"), ("ingredient", "Item", "ingredient"),
                      ("arrived", "Arrived at", "time")],
    "quality": [("supplier", "Supplier", "supplier"), ("ingredient", "Item", "ingredient"),
                ("rejected_kg", "Sent back", "number")],
    "price_change": [("supplier", "Supplier", "supplier"), ("ingredient", "Item", "ingredient"),
                     ("old_price", "Old rate (Rs)", "number"), ("new_price", "New rate (Rs)", "number")],
    "event_demand": [("event", "What", "event")],
    "rule": [("supplier_avoid", "Don't buy from", "supplier"), ("prefer", "Buy from", "supplier"),
             ("ingredient", "Item", "ingredient"), ("weekday", "On", "weekday")],
    "note": [],
}

_HHMM = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None  # not NaN


def clean_data(kind: str, data: dict, strict: bool = True) -> dict[str, str]:
    """Only the details this kind of note can hold, each checked. strict=False drops a bad value
    instead of refusing it (for what the parser or the AI read; a person's own edit is strict)."""
    if kind not in NOTE_FIELDS:
        raise ValueError("Choose what kind of note this is.")
    out: dict[str, str] = {}

    def bad(msg: str) -> None:
        if strict:
            raise ValueError(msg)

    for key, label, typ in NOTE_FIELDS[kind]:
        raw = (data or {}).get(key)
        v = "" if raw is None else str(raw).strip()
        if not v:
            continue
        if typ == "ingredient":
            if v in catalog.INGREDIENTS or (kind == "rule" and v == "any"):
                out[key] = v
            elif v != "unknown":
                bad(f"{label}: choose an item from the list.")
        elif typ == "supplier":
            if v in catalog.SUPPLIERS:
                out[key] = v
            else:
                bad(f"{label}: choose a supplier from the list.")
        elif typ == "time":
            m = _HHMM.fullmatch(v)
            if m:
                out[key] = f"{int(m.group(1)):02d}:{m.group(2)}"
            else:
                bad(f"{label}: use a time like 20:30.")
        elif typ in ("number", "count"):
            f = _num(v)
            if f is None or not 0 <= f <= 100000:
                bad(f"{label}: type a number.")
            elif typ == "count" and f != int(f):
                bad(f"{label}: type a whole number.")
            else:
                out[key] = str(int(f)) if typ == "count" else f"{f:g}"
        elif typ == "event":
            if v in EVENTS:
                out[key] = v
            else:
                bad(f"{label}: choose from the list.")
        elif typ == "weekday":
            if v in catalog.WEEKDAYS or v == "any":
                out[key] = v
            else:
                bad(f"{label}: choose a day.")

    if kind == "stockout" and "ingredient" not in out:
        bad("Choose what ran out.")
    if kind == "short_weight" and "billed_kg" in out and "received_kg" in out \
            and float(out["received_kg"]) > float(out["billed_kg"]):
        bad("Weighed here can't be more than what's on the bill.")
        out.pop("received_kg", None)
    if kind == "rule":
        if out.get("supplier_avoid") and out.get("supplier_avoid") == out.get("prefer"):
            bad("A rule can't avoid and use the same supplier.")
            out.pop("prefer", None)
        if not out.get("supplier_avoid") and not out.get("prefer"):
            bad("A rule needs a supplier to avoid or one to buy from.")
        out.setdefault("ingredient", "any")
        out.setdefault("weekday", "any")
    if kind == "late_delivery" and "supplier" in out and "arrived" in out:
        due = catalog.SUPPLIERS[out["supplier"]]["due"]
        h, m = (int(x) for x in out["arrived"].split(":"))
        dh, dm = (int(x) for x in due.split(":"))
        out.update({"due": due, "minutes_late": str(max(0, h * 60 + m - dh * 60 - dm))})
    return out


def _and(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def describe(kind: str, data: dict, note: str = "") -> str:
    """One plain English line for a note, written from its details (never by the AI)."""
    info = catalog.INGREDIENTS.get(data.get("ingredient", ""))
    item = info["name"].lower() if info else ""
    unit = info["unit"] if info else "kg"
    sup = catalog.SUPPLIERS.get(data.get("supplier", ""))
    who = sup["name"] if sup else "A supplier"
    num = lambda k: _num(data.get(k))  # noqa: E731
    if kind == "stockout":
        lost = [(catalog.DISHES[d]["short"], int(num(f"lost_{d}") or 0)) for d in catalog.DISHES]
        lost = [(name, n) for name, n in lost if n]
        text = f"{info['name'] if info else 'Stock'} ran out"
        text += f" at {data['runout_time']}" if data.get("runout_time") else ""
        if lost:
            text += "; about " + _and([f"{n} {name}" for name, n in lost]) + " orders turned away"
        return text + "."
    if kind == "waste":
        q = num("qty")
        return f"{q:g} {unit} {item or 'food'} thrown away." if q else f"{info['name'] if info else 'Food'} thrown away."
    if kind == "short_weight":
        b, r = num("billed_kg"), num("received_kg")
        frm = f" from {sup['name']}" if sup else ""
        if b and r is not None and r <= b:
            return f"Billed {b:g} {unit} {item}{frm} but only {r:g} {unit} arrived.".replace("  ", " ")
        return f"{info['name'] if info else 'A delivery'}{frm} came short (amounts not noted)."
    if kind == "late_delivery":
        text = f"{who} delivered {item + ' ' if item else ''}late"
        if data.get("arrived"):
            text += f", at {data['arrived']}"
            if num("minutes_late") and data.get("due"):
                text += f" ({int(num('minutes_late'))} minutes after {data['due']})"
        return text + "."
    if kind == "quality":
        q = num("rejected_kg")
        return f"Quality problem: {who}'s {item or 'delivery'} was not good" + (f"; {q:g} {unit} sent back." if q else ".")
    if kind == "price_change":
        old, new = num("old_price"), num("new_price")
        if old and new:
            return (f"Price of {item or 'an item'}" + (f" from {sup['name']}" if sup else "")
                    + f" went from Rs {old:g} to Rs {new:g}.")
        return note.strip() or "Price change."
    if kind == "event_demand":
        return {"ipl": "IPL match night.", "rain": "Rain; more delivery orders.", "festival": "Festival; busy night.",
                "busy": "Busy night."}.get(data.get("event", ""), "Busy night.")
    if kind == "rule":
        wd = data.get("weekday", "any")
        when = "" if wd in ("any", "", None) else f" on {catalog.WEEKDAY_NAMES[catalog.WEEKDAYS.index(wd)]}s"
        what = item or "anything"
        parts = []
        if data.get("supplier_avoid") in catalog.SUPPLIERS:
            parts.append(f"do not buy {what} from {catalog.SUPPLIERS[data['supplier_avoid']]['name']}{when}")
        if data.get("prefer") in catalog.SUPPLIERS:
            parts.append(f"buy {what} from {catalog.SUPPLIERS[data['prefer']]['name']}{when}")
        return "Owner's rule: " + ("; ".join(parts) if parts else note.strip()) + "."
    return note.strip()


def fields_for(role: str) -> dict:
    """The note shapes and choices, for the check-before-save card and the edit form."""
    kinds = list(KIND_LABELS)
    if role == "chef":
        kinds = ["stockout", "waste", "event_demand", "quality", "note"]
    elif role == "worker":
        kinds = ["late_delivery", "short_weight", "quality", "price_change", "waste", "note"]
    return {
        "kinds": [[k, KIND_LABELS[k]] for k in kinds],
        "fields": {k: [{"key": key, "label": label, "type": typ} for key, label, typ in v]
                   for k, v in NOTE_FIELDS.items()},
        "options": {
            "ingredient": [[k, v["name"], v["unit"]] for k, v in catalog.INGREDIENTS.items()],
            "supplier": [[k, v["name"]] for k, v in catalog.SUPPLIERS.items()],
            "weekday": [["any", "Any day"]] + [[d, catalog.WEEKDAY_NAMES[i]] for i, d in enumerate(catalog.WEEKDAYS)],
            "event": [[k, v] for k, v in EVENTS.items()],
        },
    }


EXTRACT_PROMPT = """Extract the details of this restaurant kitchen message. Reply with JSON only.
Suppliers: A = Sri Lakshmi Poultry (chicken, mutton), B = Royal Chicken Centre (chicken),
C = Sai Krishna Dairy (paneer, curd, cream, butter), D = Fresh Farm Traders (onion, tomato, mixed veg),
E = Annapurna Wholesale (rice).
Ingredients: chicken, mutton, paneer, curd, cream, butter, onion, tomato, mixed_veg, rice.
Fields (leave out what the message does not say; numbers as plain numbers):
kind: one of stockout, waste, late_delivery, short_weight, quality, price_change, event_demand, rule, note
summary: one plain English sentence of what happened
ingredient, supplier (A-E), supplier_avoid (A-E), prefer (A-E), weekday (Mon..Sun or any),
runout_time (HH:MM 24h), lost_chicken_biryani, lost_chicken_65, qty (kg), billed_kg, received_kg,
arrived (HH:MM), old_price, new_price, event (ipl, rain, festival), rejected_kg
Message: """


async def extract_note(text: str, day: date, author: str, time: str, llm: LLM) -> MemoryEvent:
    ev = parse_note(text, day, author, time)
    got: dict = {}
    if llm.enabled:
        try:
            msg = await llm.complete([{"role": "user", "content": EXTRACT_PROMPT + text}], temperature=0, json_mode=True)
            got = json.loads(msg.content or "{}")
        except Exception:  # noqa: BLE001 - the parser's result stands
            got = {}
        if not isinstance(got, dict):
            got = {}
    kind = got.get("kind") if got.get("kind") in KINDS else ev.kind
    if kind != ev.kind:
        ev.kind = kind
        ev.event_id = f"{day.isoformat()}-{kind}-live-{uuid.uuid4().hex[:6]}"
    # Only details this kind can hold, each checked. A good value from the AI wins; a bad one (an item
    # or time the planner can't read) is dropped, and the parser's reading of that detail stays.
    ai = {k: v for k, v in got.items() if k not in ("kind", "summary") and v not in (None, "")}
    ai_ok = {k: v for k, v in clean_data(ev.kind, ai, strict=False).items() if k in ai}
    ev.data = clean_data(ev.kind, {**clean_data(ev.kind, ev.data, strict=False), **ai_ok}, strict=False)
    if ev.kind == "note" and isinstance(got.get("summary"), str) and got["summary"].strip():
        ev.summary = got["summary"].strip()[:300]
    else:
        ev.summary = describe(ev.kind, ev.data, text)  # always matches the details shown and saved
    return ev


def build_event(text: str, kind: str, data: dict, *, day: date, author: str, time: str,
                event_id: str | None = None, summary: str | None = None) -> MemoryEvent:
    """A note as a person checked or edited it. Its details are checked strictly (a ValueError says
    what to fix) and its summary is written from them."""
    clean = clean_data(kind, data, strict=True)
    note = text.strip()
    return MemoryEvent(
        event_id=event_id or f"{day.isoformat()}-{kind}-live-{uuid.uuid4().hex[:6]}",
        day=day, kind=kind, note=note, author=author, time=time, data=clean,
        summary=(summary.strip()[:300] if kind == "note" and summary and summary.strip() else describe(kind, clean, note)),
    )
