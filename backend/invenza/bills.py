"""Bill scanning: read a purchase bill (a photo, or pasted text), decide which store it came from
and what it cost, check it, and log it.

The work is split the same way as in the rest of the app:

- The AI *reads*. From a photo or pasted text it finds the store name, the bill number and date,
  every line (also spices, oil, gas and packaging), the tax lines and the printed total.
- Code *decides and checks*. It matches the store to a regular supplier, adds up the lines and
  compares them with the printed total, compares each rate with what that supplier usually charges,
  and works out an expiry date for every ingredient the kitchen tracks.
- Memory *remembers*. When the bill is saved, the purchase and any price rise go to Hindsight, so the
  order planner, the supplier scorecard and the chat know about them.

Nothing is saved until someone has seen what was read: `read_bill` makes a draft, `settle` checks
it (again after every edit), and the service saves it. Photos need the AI key (Groq vision); pasted
text also works offline with the rule-based parser below.
"""

from __future__ import annotations

import base64
import json
import re
import uuid
from datetime import date, timedelta

from . import catalog
from .db import KitchenDB
from .llm import LLM, numbers_in
from .memory import MemoryEvent

MAX_IMAGE_BYTES = 2_000_000
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
EXPIRING_DAYS = 2       # an item counts as "expiring soon" when it expires within this many days
class DuplicateBill(ValueError):
    """The bill looks already saved (same store and bill number, or same date and total)."""


PRICE_RISE_PCT = 3.0    # a rate this much above a supplier's usual rate is remembered as a price rise
ROUNDING = 1.0          # rupees: printed totals are often rounded off
MAX_LINES = 80
CATEGORIES = ("meat", "dairy", "vegetables", "grocery", "packaging", "fuel", "other")
PAYMENTS = ("cash", "upi", "card", "credit")
PAYMENT_LABELS = {"cash": "cash", "upi": "UPI", "card": "card", "credit": "credit (to pay later)"}
CATEGORY_OF = {"chicken": "meat", "mutton": "meat", "paneer": "dairy", "curd": "dairy", "cream": "dairy",
               "butter": "dairy", "onion": "vegetables", "tomato": "vegetables", "mixed_veg": "vegetables",
               "rice": "grocery"}


def _scan_prompt() -> str:
    keys = ", ".join(catalog.INGREDIENTS)
    names = ", ".join(s["name"] for s in catalog.SUPPLIERS.values())
    return f"""You read purchase bills for an Indian restaurant. Reply with JSON only, in this shape:
{{"store": string or null, "bill_no": string or null, "bill_date": "YYYY-MM-DD" or null,
 "items": [{{"name": string, "ingredient": string or null, "qty": number or null, "unit": string or null,
            "unit_price": number or null, "amount": number or null, "category": string,
            "expiry": "YYYY-MM-DD" or null}}],
 "subtotal": number or null, "tax_lines": [number], "discount": number or null, "total": number or null,
 "payment": "cash" or "upi" or "card" or "credit" or null}}
What the fields mean:
- store: the shop or supplier that issued the bill, as printed at the top. The restaurant's regular
  suppliers are {names}. If the bill is from one of them, use that exact name.
- items: every purchased line, also spices, oil, gas and packaging. name: as printed, short.
  ingredient: one of {keys} when the line is that ingredient, else null.
  unit: kg, g, L, ml, pcs or pack. unit_price: the rate. amount: the line total as printed.
  category: one of {", ".join(CATEGORIES)}.
  expiry: only when the bill prints an expiry or best-before date for that line.
- tax_lines: the amount of each tax line (CGST, SGST, IGST, GST, cess).
- subtotal, discount and total as printed; total is the final amount payable.
Rules: read only what is printed. Never calculate, round or guess a number: use null instead.
Numbers are plain numbers (no commas, no currency sign). Dates on Indian bills are day/month/year.
Tax, total, round-off and discount lines are not items.
Bill:"""


SCAN_PROMPT = _scan_prompt()


# -- small helpers ----------------------------------------------------------------------------

def ingredient_for(name: str) -> str | None:
    """Map a bill line ("Paneer 2 kg", "dahi") to a tracked ingredient key."""
    low = name.lower()
    for alias in sorted(catalog.INGREDIENT_ALIASES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(alias)}\b", low):
            return catalog.INGREDIENT_ALIASES[alias]
    for key, info in catalog.INGREDIENTS.items():
        if info["name"].lower() in low:
            return key
    return None


def _flat(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def match_supplier(store: str | None) -> str | None:
    """The regular supplier a store name belongs to ("SAI KRISHNA DAIRY, Jayanagar" -> "C"), or None.

    Only the supplier's own name counts ("Sri Lakshmi", "SriLakshmi"), not a single word of it:
    "Lakshmi Provision Stores" is a different shop from Sri Lakshmi Poultry."""
    if not store:
        return None
    flat = _flat(store)
    for code, s in catalog.SUPPLIERS.items():
        if _flat(s["short"]) in flat:
            return code
    return None


def store_key(store: str | None, code: str | None) -> str | None:
    """One key per store, so the same shop spelled two ways is still one shop."""
    if code:
        return f"supplier:{code}"
    return _flat(store) if store and _flat(store) else None


def _num(v) -> float | None:
    """A positive number from the AI or a form ("1,180.50", "₹ 400", 400), or None."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, str):
        v = re.sub(r"(?i)rs\.?|inr|[₹,\s]", "", v)
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if 0 < f < 10_000_000 else None  # also drops NaN and infinity


def _text(v, limit: int) -> str | None:
    if not isinstance(v, str):
        return None
    v = re.sub(r"\s+", " ", v).strip(" .,:-")
    return v[:limit] or None


def _n(x: float) -> str:
    """400.0 -> '400', 1180.5 -> '1,180.5'."""
    return f"{x:,.2f}".rstrip("0").rstrip(".")


_UNITS = {"kg": "kg", "kgs": "kg", "kilo": "kg", "kilos": "kg",
          "g": "g", "gm": "g", "gms": "g", "gram": "g", "grams": "g",
          "l": "L", "lt": "L", "ltr": "L", "ltrs": "L", "litre": "L", "litres": "L", "liter": "L", "liters": "L",
          "ml": "ml",
          "pc": "pcs", "pcs": "pcs", "piece": "pcs", "pieces": "pcs", "nos": "pcs",
          "pack": "pack", "packs": "pack", "pkt": "pack", "pkts": "pack", "packet": "pack", "packets": "pack"}


def _unit(v) -> str | None:
    return _UNITS.get(str(v or "").strip().lower().rstrip("."))


def _payment(v) -> str | None:
    low = str(v or "").lower()
    if re.search(r"\b(upi|gpay|google pay|phonepe|paytm|bhim)\b", low):
        return "upi"
    if re.search(r"\b(card|visa|mastercard|rupay)\b", low):
        return "card"
    if re.search(r"\b(credit|udhaar|udhar)\b", low):
        return "credit"
    if re.search(r"\bcash\b", low):
        return "cash"
    return None


def _clean_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y + 2000 if y < 100 else y, m, d)
    except ValueError:
        return None


_DMY = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b")
_YMD = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_EXP = re.compile(r"(?:exp\w{0,5}|best\s*before|use\s*by|bb)\s*[:#.-]?\s*(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})", re.I)


def _date_from(text: str) -> date | None:
    for m in _YMD.finditer(text):
        d = _clean_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            return d
    for m in _DMY.finditer(text):
        d = _clean_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if d:
            return d
    return None


def _iso(v) -> date | None:
    """A strict YYYY-MM-DD date from a form, or None."""
    try:
        return date.fromisoformat(str(v)) if v else None
    except ValueError:
        return None


_CATEGORY_WORDS = [
    ("packaging", r"box|boxes|container|cover|bag|bags|foil|wrap|parcel|cup|cups|tissue|straw"),
    ("fuel", r"gas|cylinder|lpg|charcoal|coal|firewood"),
    ("meat", r"chicken|mutton|fish|prawn|egg|eggs|keema"),
    ("dairy", r"milk|paneer|curd|dahi|cream|butter|ghee|cheese|khoa"),
    ("vegetables", r"onion|tomato|potato|veg|vegetable|vegetables|chilli|chillies|ginger|garlic|coriander|"
                   r"mint|lemon|carrot|beans|capsicum|cabbage|cucumber"),
    ("grocery", r"rice|oil|masala|powder|salt|sugar|dal|atta|maida|flour|spice|spices|jeera|haldi|besan|"
                r"tea|coffee|vinegar|sauce|saffron|kesar|elaichi|cardamom|cashew|kaju"),
]


def _category(v, name: str, ingredient: str | None) -> str:
    if v in CATEGORIES:
        return v
    if ingredient:
        return CATEGORY_OF[ingredient]
    low = name.lower()
    for cat, words in _CATEGORY_WORDS:
        if re.search(rf"\b({words})\b", low):
            return cat
    return "other"


def _line(name: str, ingredient: str | None, qty: float | None, unit, unit_price: float | None,
          amount: float | None, category=None, expiry: date | None = None) -> dict:
    """One bill line in the shape the rest of the module uses. Grams and millilitres become kg and
    litres (a printed rate is then taken as per kg or litre); a missing amount or rate is worked out
    from the other two numbers."""
    unit = _unit(unit) or (catalog.INGREDIENTS[ingredient]["unit"] if ingredient else None)
    if unit in ("g", "ml") and qty:
        qty, unit = qty / 1000.0, ("kg" if unit == "g" else "L")
    if amount is None and qty and unit_price:
        amount = round(qty * unit_price, 2)
    elif unit_price is None and qty and amount:
        unit_price = round(amount / qty, 2)
    return {"name": name, "ingredient": ingredient, "qty": qty, "unit": unit, "unit_price": unit_price,
            "amount": amount, "category": _category(category, name, ingredient),
            "expiry": expiry.isoformat() if expiry else None}


# -- reading pasted text without the AI ---------------------------------------------------------

_META = re.compile(r"\b(bill|invoice|receipt|date|dated|gstin|phone|ph|mob|mobile|tel|address|fssai|thank|thanks|"
                   r"customer|cashier|counter|items?|qty|rate|amount|particulars|description|hsn|"
                   r"s\.?\s*no|sl\.?\s*no)\b", re.I)
_PAID = re.compile(r"\b(paid|payment|mode|tender|by)\b", re.I)
_SUBTOTAL = re.compile(r"\bsub\s*-?\s*total\b", re.I)
_TOTAL = re.compile(r"\b(grand\s*total|net\s*(?:amount|payable|total)|total\s*(?:amount|payable|due)?|"
                    r"amount\s*(?:payable|due)|to\s*pay)\b", re.I)
_TOTAL_STRONG = re.compile(r"\b(grand|net|payable|due|to\s*pay)\b", re.I)
_TAX = re.compile(r"\b(c\s*gst|s\s*gst|i\s*gst|gst|vat|cess|tax)\b", re.I)
_DISCOUNT = re.compile(r"\b(discount|disc|less)\b", re.I)
_ROUND = re.compile(r"\bround(?:ed|ing)?\s*-?\s*off\b", re.I)
_BILLNO = re.compile(r"\b(?:bill|invoice|inv|receipt)\s*(?:no|number|#)\.?\s*[:#-]?\s*([A-Za-z0-9][A-Za-z0-9/-]{0,20})", re.I)
_QTY = re.compile(r"(\d+(?:\.\d+)?)\s*(kgs?|kilos?|litres?|liters?|ltrs?|lt|l|grams?|gms?|gm|g|ml|pcs?|pieces?|nos|"
                  r"packs?|pkts?|packets?)\b", re.I)
_TIMES = re.compile(r"[x×]\s*(\d+(?:\.\d+)?)\b", re.I)
_RATE = re.compile(r"(?:@|\brate\s*[:=]?)\s*(?:rs\.?|₹|inr)?\s*(\d+(?:\.\d+)?)"
                   r"|(?:rs\.?|₹|inr)?\s*(\d+(?:\.\d+)?)\s*/\s*(?:kg|l|ltr|litre|pc|pcs|pack|unit)\b", re.I)
_AMOUNT = re.compile(r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_SERIAL = re.compile(r"^\s*\d{1,3}[.)]\s+")
_NOT_FRESH = re.compile(r"\b(masala|powder|essence|flavou?r|biscuits?|chips|pickle)\b", re.I)


def _strip_noise(line: str) -> str:
    """Drop expiry clauses, dates and percentages so their numbers are not read as prices."""
    line = _EXP.sub(" ", line)
    line = _YMD.sub(" ", line)
    line = _DMY.sub(" ", line)
    return re.sub(r"\d+(?:\.\d+)?\s*%", " ", line)


def _amounts(text: str) -> list[float]:
    return [float(m.replace(",", "")) for m in _AMOUNT.findall(text)]


def _last_amount(line: str) -> float | None:
    nums = _amounts(_strip_noise(line))
    return nums[-1] if nums and nums[-1] > 0 else None


def _parse_item(line: str) -> dict | None:
    """One item line: name, quantity, rate and line total. None if the line is not an item."""
    clean = _SERIAL.sub("", _strip_noise(line))
    if not re.search(r"\d", clean):
        return None
    key = None if _NOT_FRESH.search(clean) else ingredient_for(clean)
    qty = unit = None
    m = _QTY.search(clean)
    if m:
        qty, unit = float(m.group(1)), m.group(2)
        name_part, rest = clean[:m.start()], clean[m.end():]
    else:
        t = _TIMES.search(clean) if key else None
        if t:
            qty = float(t.group(1))
            name_part, rest = clean[:t.start()], clean[t.end():]
        else:
            name_part = re.split(r"\d", clean, maxsplit=1)[0]
            rest = clean[len(name_part):]
    if not key and qty is None:
        return None  # an untracked line needs a quantity with a unit to count as an item
    rate = None
    r = _RATE.search(rest)
    if r:
        rate = float(r.group(1) or r.group(2))
        rest = rest[:r.start()] + " " + rest[r.end():]
    nums = [x for x in _amounts(rest) if x > 0]
    amount = None
    if rate is not None:
        amount = nums[-1] if nums else None
    elif len(nums) >= 2:
        rate, amount = nums[0], nums[-1]
    elif nums:
        amount = nums[0]
    name = _text(re.sub(r"[-–:=|*]+", " ", name_part), 60)
    if not name:
        name = catalog.INGREDIENTS[key]["name"] if key else None
    if not name:
        return None
    exp = _EXP.search(line)
    return _line(name, key, qty, unit, rate, amount, None, _date_from(exp.group(1)) if exp else None)


def parse_bill_text(text: str) -> dict:
    """Rule-based reading of a pasted bill, used when the AI is not available (or fails)."""
    store = None
    lines: list[dict] = []
    totals: list[tuple[bool, float]] = []
    subtotal = discount = None
    tax = 0.0
    bill_no = payment = None
    for raw in text.splitlines()[:200]:
        line = raw.strip()
        if not line:
            continue
        if _SUBTOTAL.search(line):
            subtotal = _last_amount(line)
            continue
        if _ROUND.search(line):
            continue
        if _TOTAL.search(line) and not _QTY.search(line):
            amount = _last_amount(line)
            if amount:
                totals.append((bool(_TOTAL_STRONG.search(line)), amount))
            continue
        if _TAX.search(line) and not re.search(r"gstin", line, re.I):
            tax += _last_amount(line) or 0.0
            continue
        if _DISCOUNT.search(line):
            discount = _last_amount(line)
            continue
        b = _BILLNO.search(line)
        if b:
            bill_no = b.group(1)
            continue
        if _payment(line) and not _QTY.search(line) and (_PAID.search(line) or len(line.split()) <= 2):
            payment = _payment(line)
            continue
        if _META.search(line) and not _QTY.search(line):
            continue
        item = _parse_item(line)
        if item and len(lines) < MAX_LINES:
            lines.append(item)
        elif store is None and not item and len(re.findall(r"[A-Za-z]", line)) >= 3 and not re.search(r"\d{3,}", line):
            store = _text(line, 80)
    if not match_supplier(store):  # a regular supplier named anywhere on the bill
        code = match_supplier(text)
        if code:
            store = catalog.SUPPLIERS[code]["name"]
    strong = [a for s, a in totals if s]
    total = strong[-1] if strong else (totals[-1][1] if totals else None)
    return {"store": store, "bill_no": bill_no, "bill_date": _date_from(_EXP.sub(" ", text)), "lines": lines,
            "subtotal": subtotal, "tax": round(tax, 2) or None, "discount": discount, "total": total,
            "payment": payment, "how": "rules"}


# -- reading with the AI ------------------------------------------------------------------------

def _from_ai(got: dict, source: str | None) -> dict:
    """The AI's JSON as a draft. With pasted text, any number that is not in the text is dropped:
    the AI reads, it does not get to make numbers up."""
    allowed = numbers_in(source) if source is not None else None

    def n(v) -> float | None:
        x = _num(v)
        if x is None or (allowed is not None and not numbers_in(_n(x).replace(",", "")) <= allowed):
            return None
        return x

    lines = []
    for it in (got.get("items") or [])[:MAX_LINES]:
        if not isinstance(it, dict):
            continue
        name = _text(it.get("name"), 60)
        raw = it.get("ingredient")
        ing = raw if raw in catalog.INGREDIENTS else (ingredient_for(raw) if isinstance(raw, str) and raw else None)
        if not name and not ing:
            continue
        lines.append(_line(name or catalog.INGREDIENTS[ing]["name"], ing, n(it.get("qty")), it.get("unit"),
                           n(it.get("unit_price")), n(it.get("amount")), it.get("category"),
                           _date_from(str(it.get("expiry") or ""))))
    tax_lines = got.get("tax_lines") if isinstance(got.get("tax_lines"), list) else []
    taxes = [n(x) for x in tax_lines[:10]]
    tax = round(sum(x for x in taxes if x), 2) or n(got.get("tax"))  # code adds the tax lines up
    return {"store": _text(got.get("store"), 80), "bill_no": _text(got.get("bill_no"), 40),
            "bill_date": _date_from(str(got.get("bill_date") or "")), "lines": lines,
            "subtotal": n(got.get("subtotal")), "tax": tax or None, "discount": n(got.get("discount")),
            "total": n(got.get("total")), "payment": _payment(got.get("payment")), "how": "AI"}


async def read_bill(raw: bytes | None, content_type: str, text: str, llm: LLM) -> dict:
    """Read one bill (a photo, or pasted text) into a draft. Nothing is checked or saved here."""
    if raw:
        if not llm.enabled:
            raise ValueError("Reading a bill photo needs the AI key (GROQ_API_KEY). Paste the bill text instead.")
        data_url = f"data:{content_type};base64,{base64.b64encode(raw).decode('ascii')}"
        try:
            msg = await llm.complete(
                [{"role": "user", "content": [
                    {"type": "text", "text": SCAN_PROMPT},
                    {"type": "image_url", "image_url": {"url": data_url}}]}],
                temperature=0, json_mode=True, model=llm.vision_model)
            draft = _from_ai(json.loads(msg.content or "{}"), None)
        except Exception as err:  # noqa: BLE001 - the model may not read images; say so kindly
            raise ValueError(f"Could not read the photo ({err}). Try pasting the bill text instead.") from err
        if not draft["lines"] and not draft["total"]:
            raise ValueError("No items or total found in that photo. Try a sharper photo, or paste the bill text.")
        return draft
    if not text.strip():
        raise ValueError("Choose a bill photo or paste the bill text.")
    draft = parse_bill_text(text)
    if llm.enabled:
        try:
            msg = await llm.complete([{"role": "user", "content": f"{SCAN_PROMPT}\n{text}"}],
                                     temperature=0, json_mode=True)
            ai = _from_ai(json.loads(msg.content or "{}"), text)
            if ai["lines"]:  # the AI's reading wins when it finds items; the parser fills what it missed
                draft = {k: (ai[k] if ai.get(k) not in (None, []) else draft[k]) for k in draft}
                draft["how"] = "AI"
        except Exception:  # noqa: BLE001 - the rule-based reading stands
            pass
    if not draft["lines"] and not draft["total"]:
        raise ValueError("No items found on that bill. Check the photo, or paste the bill text.")
    return draft


def draft_from_form(body: dict) -> dict:
    """A draft sent back from the review screen. Everything is checked again: the page is not trusted."""
    lines = []
    for item in (body.get("lines") or [])[:MAX_LINES]:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name"), 60)
        ing = item.get("ingredient") if item.get("ingredient") in catalog.INGREDIENTS else None
        if not name and not ing:
            continue
        lines.append(_line(name or catalog.INGREDIENTS[ing]["name"], ing, _num(item.get("qty")), item.get("unit"),
                           _num(item.get("unit_price")), _num(item.get("amount")), item.get("category"),
                           _iso(item.get("expiry"))))
    if not lines:
        raise ValueError("A bill needs at least one item.")
    return {"store": _text(body.get("store"), 80), "bill_no": _text(body.get("bill_no"), 40),
            "bill_date": _iso(body.get("bill_date")), "lines": lines, "subtotal": _num(body.get("subtotal")),
            "tax": _num(body.get("tax")), "discount": _num(body.get("discount")), "total": _num(body.get("total")),
            "payment": body.get("payment") if body.get("payment") in PAYMENTS else None,
            "how": body.get("how") if body.get("how") in ("AI", "rules") else "rules"}


# -- deciding: store, cost, checks ----------------------------------------------------------------

def _price_checks(lines: list[dict], code: str | None, db: KitchenDB, today: date) -> list[dict]:
    """Each tracked ingredient's rate against what the store usually charges (a regular supplier), or
    against the cheapest regular supplier (any other shop)."""
    out = []
    for l in lines:
        ing, rate = l["ingredient"], l["unit_price"]
        if not ing or not rate or l["unit"] != catalog.INGREDIENTS[ing]["unit"]:
            continue
        name, unit = catalog.INGREDIENTS[ing]["name"], catalog.INGREDIENTS[ing]["unit"]
        if code and ing in catalog.SUPPLIERS[code]["prices"]:
            short = catalog.SUPPLIERS[code]["short"]
            usual = db.latest_price(code, ing, today)
            pct = (rate - usual) / usual * 100
            if pct >= PRICE_RISE_PCT:
                out.append({"ingredient": ing, "supplier": code, "rate": rate, "usual": usual, "pct": round(pct, 1),
                            "rise": True, "text": f"{name} at ₹{_n(rate)}/{unit} is up from {short}'s usual "
                                                  f"₹{_n(usual)} (+{round(pct)}%). This goes to memory as a price rise."})
            elif pct <= -PRICE_RISE_PCT:
                out.append({"ingredient": ing, "supplier": code, "rate": rate, "usual": usual, "pct": round(pct, 1),
                            "rise": False, "text": f"{name} at ₹{_n(rate)}/{unit} is below {short}'s usual ₹{_n(usual)}."})
        elif not code:
            options = sorted((db.latest_price(c, ing, today), c) for c in catalog.supplier_for(ing))
            if options:
                best, c = options[0]
                diff = rate - best
                if abs(diff) >= 0.5:
                    out.append({"ingredient": ing, "supplier": c, "rate": rate, "usual": best,
                                "pct": round(diff / best * 100, 1), "rise": False,
                                "text": f"{name} at ₹{_n(rate)}/{unit} is ₹{_n(abs(diff))} "
                                        f"{'more' if diff > 0 else 'less'} than {catalog.SUPPLIERS[c]['short']} "
                                        f"(₹{_n(best)})."})
    return out


def settle(draft: dict, db: KitchenDB, today: date, time_label: str = "", author: str = "") -> dict:
    """Decide the store and the cost, and check the bill. Code does all the maths here.

    - store: a regular supplier when the name matches one, else the name as printed (a new store).
    - total: the printed total when there is one, else the lines added up (plus tax, less discount).
    - check: whether the lines add up to the printed total.
    - prices: rates against the usual ones; a rise at a regular supplier goes to memory on save.
    - rows: the expiry log, one row per tracked ingredient.
    """
    warnings: list[str] = []
    lines = []
    for l in draft["lines"]:
        l = dict(l)
        qty, rate, amount = l["qty"], l["unit_price"], l["amount"]
        if qty and rate and amount and abs(qty * rate - amount) > max(ROUNDING, amount * 0.01):
            warnings.append(f"{l['name']}: {_n(qty)} × ₹{_n(rate)} is ₹{_n(qty * rate)}, "
                            f"but the line says ₹{_n(amount)}.")
        lines.append(l)

    lines_total = round(sum(l["amount"] for l in lines if l["amount"] is not None), 2)
    unpriced = [l["name"] for l in lines if l["amount"] is None]
    tax, discount = draft.get("tax") or 0.0, draft.get("discount") or 0.0
    expected = round(lines_total + tax - discount, 2)
    extras = (" plus tax" if tax else "") + (" less discount" if discount else "")
    printed = draft.get("total")
    if unpriced:
        warnings.append(f"No price for: {', '.join(unpriced[:5])}{'…' if len(unpriced) > 5 else ''}.")
    subtotal = draft.get("subtotal")
    if subtotal and not unpriced and abs(subtotal - lines_total) > ROUNDING:
        warnings.append(f"The bill's subtotal is ₹{_n(subtotal)}, but the lines add up to ₹{_n(lines_total)}.")

    if printed:
        total, source = printed, "bill"
        diff = round(printed - expected, 2)
        if unpriced:
            check = {"ok": False, "text": f"Total ₹{_n(printed)} from the bill; some lines have no price, so it "
                                          "could not be checked."}
        elif abs(diff) <= ROUNDING:
            check = {"ok": True, "text": f"The lines{extras} add up to the bill total of ₹{_n(printed)}."}
        else:
            hint = "a missed line" if tax else "a missed line or tax"
            check = {"ok": False, "text": f"The lines{extras} add up to ₹{_n(expected)}, but the bill says "
                                          f"₹{_n(printed)} (₹{_n(abs(diff))} {'more' if diff > 0 else 'less'}). "
                                          f"Check for {hint}."}
    elif lines_total:
        total, source = expected, "added up"
        check = {"ok": not unpriced, "text": f"No total printed, so the lines{extras} were added up: ₹{_n(expected)}."}
    else:
        total, source = None, None
        check = {"ok": False, "text": "No prices found. Type the total you paid before saving."}

    store = draft.get("store")
    code = match_supplier(store)
    if code:
        store = catalog.SUPPLIERS[code]["name"]  # one spelling per regular supplier
    store_kind = "regular" if code else "new" if store else "unknown"
    bill_date = draft.get("bill_date")
    if isinstance(bill_date, str):
        bill_date = _iso(bill_date)
    if bill_date and bill_date > today + timedelta(days=1):
        warnings.append(f"The bill date {bill_date.isoformat()} is in the future. Check it.")

    key = store_key(store, code)
    dup = db.find_bill(key, draft.get("bill_no"), bill_date.isoformat() if bill_date else None, total) if key else None

    base = bill_date or today
    rows = []
    for l in lines:
        ing = l["ingredient"]
        if not ing:
            continue
        # 'expiry' stays what the bill printed; 'use_by' is what the kitchen goes by. Keeping them apart
        # means a re-check after an edit never mistakes an estimate for a printed date.
        expiry, src = (_iso(l["expiry"]), "bill") if l.get("expiry") else (None, "")
        if not expiry:
            expiry, src = base + timedelta(days=catalog.KEEPS_DAYS.get(ing, 3)), "shelf life"
        l["use_by"], l["expiry_source"] = expiry.isoformat(), src
        rows.append({"day": today.isoformat(), "time": time_label, "supplier": store, "ingredient": ing,
                     "item_name": catalog.INGREDIENTS[ing]["name"], "qty": l["qty"], "unit": l["unit"],
                     "unit_price": l["unit_price"], "amount": l["amount"], "expiry": expiry.isoformat(),
                     "expiry_source": src, "created_by": author})

    return {"store": store, "supplier": store, "supplier_code": code, "store_kind": store_kind,
            "store_key": key, "bill_no": draft.get("bill_no"),
            "bill_date": bill_date.isoformat() if bill_date else None, "payment": draft.get("payment"),
            "lines": lines, "lines_total": lines_total, "subtotal": subtotal, "tax": tax or None,
            "discount": discount or None, "total": total, "total_printed": printed, "total_source": source,
            "check": check, "warnings": warnings, "prices": _price_checks(lines, code, db, today),
            "duplicate": dup, "how": draft.get("how", "rules"), "rows": rows}


# -- remembering ---------------------------------------------------------------------------------

def memory_events(bill: dict, author: str, today: date, time_label: str) -> list[MemoryEvent]:
    """What a saved bill teaches the memory: the purchase itself, and any price rise."""
    out: list[MemoryEvent] = []

    def add(kind: str, note: str, summary: str, **data) -> None:
        out.append(MemoryEvent(event_id=f"{today.isoformat()}-{kind}-bill-{uuid.uuid4().hex[:6]}", day=today,
                               kind=kind, note=note, summary=summary, author=author, time=time_label,
                               data={k: str(v) for k, v in data.items() if v is not None}))

    store = bill["store"] or "an unknown store"
    items = []
    for l in bill["lines"][:12]:
        part = l["name"]
        if l["qty"]:
            part += f" {_n(l['qty'])} {l['unit'] or ''}".rstrip()
        if l["unit_price"]:
            part += f" @ Rs {_n(l['unit_price'])}"
        items.append(part)
    more = f" and {len(bill['lines']) - 12} more" if len(bill["lines"]) > 12 else ""
    total = f" Total Rs {_n(bill['total'])}" if bill["total"] else ""
    paid = f", paid by {PAYMENT_LABELS[bill['payment']]}" if bill.get("payment") in PAYMENT_LABELS else ""
    n = len(bill["lines"])
    add("purchase",
        f"Bill from {store}{' no. ' + bill['bill_no'] if bill.get('bill_no') else ''}: {', '.join(items)}{more}.{total}{paid}.",
        f"Bought {n} item{'s' if n != 1 else ''} from {store}" + (f" for Rs {_n(bill['total'])}." if bill["total"] else "."),
        store=bill["store"], supplier=bill.get("supplier_code"), total=_n(bill["total"]) if bill["total"] else None,
        items=str(n), bill_no=bill.get("bill_no"), source="bill-scan")
    for p in bill["prices"]:
        if not p["rise"]:
            continue
        s = catalog.SUPPLIERS[p["supplier"]]
        ing = catalog.INGREDIENTS[p["ingredient"]]
        add("price_change",
            f"Bill from {s['name']}: {ing['name'].lower()} charged at Rs {_n(p['rate'])}/{ing['unit']}, "
            f"usual rate Rs {_n(p['usual'])}.",
            f"{s['name']} raised the {ing['name'].lower()} price from Rs {_n(p['usual'])} to Rs {_n(p['rate'])} "
            f"per {ing['unit']}.",
            supplier=p["supplier"], ingredient=p["ingredient"], old_price=_n(p["usual"]).replace(",", ""),
            new_price=_n(p["rate"]).replace(",", ""), source="bill-scan")
    return out


def spend_summary(saved: list[dict]) -> dict:
    """What the scanned bills add up to, by store and by kind of item. Plain sums, no AI."""
    by_store: dict[str, dict] = {}
    by_cat: dict[str, float] = {}
    total = 0.0
    for b in saved:
        if not b.get("total"):
            continue
        total += b["total"]
        key = b.get("store_key") or "unknown"
        s = by_store.setdefault(key, {"store": b.get("store") or "Unknown store", "regular": bool(b.get("supplier")),
                                      "total": 0.0, "bills": 0})
        s["total"] += b["total"]
        s["bills"] += 1
        for l in b.get("lines") or []:
            if l.get("amount"):
                by_cat[l.get("category") or "other"] = by_cat.get(l.get("category") or "other", 0.0) + l["amount"]
    stores = sorted(by_store.values(), key=lambda s: s["total"], reverse=True)
    for s in stores:
        s["total"] = round(s["total"], 2)
    return {"total": round(total, 2), "bills": sum(s["bills"] for s in stores), "by_store": stores,
            "by_category": [{"category": c, "total": round(t, 2)}
                            for c, t in sorted(by_cat.items(), key=lambda kv: kv[1], reverse=True)]}
