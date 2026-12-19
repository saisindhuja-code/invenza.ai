"""The fake restaurant: menu, recipes, suppliers and the demo calendar.

Everything here is made up for the demo.
"""

from datetime import date, timedelta

RESTAURANT = {
    "name": "Ravi's Biryani House",
    "city": "Bengaluru",
    "seats": 40,
    "owner": "Ravi",
}

# History runs for 9 full weeks during the IPL season.
HISTORY_START = date(2026, 3, 16)  # a Monday
HISTORY_WEEKS = 9
HISTORY_END = HISTORY_START + timedelta(days=7 * HISTORY_WEEKS - 1)  # Sun 17 May 2026
DEMO_TODAY = HISTORY_END + timedelta(days=1)  # Mon 18 May 2026

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# Ingredient amounts are kilos (or litres for cream) per plate.
DISHES = {
    "chicken_biryani": {
        "name": "Chicken Dum Biryani",
        "short": "chicken biryani",
        "price": 280,
        "recipe": {"chicken": 0.250, "rice": 0.150, "onion": 0.080, "curd": 0.040},
    },
    "mutton_biryani": {
        "name": "Mutton Biryani",
        "short": "mutton biryani",
        "price": 380,
        "recipe": {"mutton": 0.220, "rice": 0.150, "onion": 0.080, "curd": 0.040},
    },
    "veg_biryani": {
        "name": "Veg Biryani",
        "short": "veg biryani",
        "price": 220,
        "recipe": {"mixed_veg": 0.150, "rice": 0.150, "onion": 0.060},
    },
    "paneer_butter_masala": {
        "name": "Paneer Butter Masala",
        "short": "paneer butter masala",
        "price": 260,
        "recipe": {"paneer": 0.150, "tomato": 0.120, "butter": 0.020, "cream": 0.030},
    },
    "chicken_65": {
        "name": "Chicken 65",
        "short": "Chicken 65",
        "price": 240,
        "recipe": {"chicken": 0.200, "curd": 0.030},
    },
}

INGREDIENTS = {
    "chicken": {"name": "Chicken", "unit": "kg"},
    "mutton": {"name": "Mutton", "unit": "kg"},
    "paneer": {"name": "Paneer", "unit": "kg"},
    "curd": {"name": "Curd", "unit": "kg"},
    "cream": {"name": "Cream", "unit": "L"},
    "butter": {"name": "Butter", "unit": "kg"},
    "onion": {"name": "Onion", "unit": "kg"},
    "tomato": {"name": "Tomato", "unit": "kg"},
    "mixed_veg": {"name": "Mixed veg", "unit": "kg"},
    "rice": {"name": "Basmati rice", "unit": "kg"},
}

SUPPLIERS = {
    "A": {"name": "Sri Lakshmi Poultry", "short": "Sri Lakshmi", "due": "08:00",
          "prices": {"chicken": 230, "mutton": 750}},
    "B": {"name": "Royal Chicken Centre", "short": "Royal Chicken", "due": "08:00",
          "prices": {"chicken": 215}},
    "C": {"name": "Sai Krishna Dairy", "short": "Sai Krishna", "due": "09:00",
          "prices": {"paneer": 400, "curd": 60, "cream": 220, "butter": 520}},
    "D": {"name": "Fresh Farm Traders", "short": "Fresh Farm", "due": "07:30",
          "prices": {"onion": 38, "tomato": 32, "mixed_veg": 45}},
    "E": {"name": "Annapurna Wholesale", "short": "Annapurna", "due": "11:00",
          "prices": {"rice": 95}},
}

# How many days each ingredient keeps. Things that keep 2+ days carry over to tomorrow.
KEEPS_DAYS = {"chicken": 1, "mutton": 1, "paneer": 3, "curd": 3, "cream": 5, "butter": 30,
              "onion": 14, "tomato": 4, "mixed_veg": 2, "rice": 90}

# Names people actually type or say, mapped to supplier codes.
SUPPLIER_ALIASES = {
    "sri lakshmi": "A", "lakshmi": "A", "srilakshmi": "A",
    "royal": "B", "royal chicken": "B",
    "sai krishna": "C", "saikrishna": "C", "dairy": "C",
    "fresh farm": "D", "freshfarm": "D",
    "annapurna": "E", "wholesale": "E",
}

INGREDIENT_ALIASES = {
    "chicken": "chicken", "murgi": "chicken", "murga": "chicken",
    "mutton": "mutton", "gosht": "mutton",
    "paneer": "paneer",
    "curd": "curd", "dahi": "curd",
    "cream": "cream", "malai": "cream",
    "butter": "butter", "makhan": "butter",
    "onion": "onion", "pyaz": "onion", "pyaaz": "onion", "kanda": "onion",
    "tomato": "tomato", "tamatar": "tomato",
    "veg": "mixed_veg", "sabzi": "mixed_veg",
    "rice": "rice", "chawal": "rice",
}

# Ingredients the nightly order covers (fresh items bought every day).
PLAN_INGREDIENTS = ["chicken", "mutton", "paneer", "curd", "onion", "tomato", "mixed_veg"]

# What Ravi orders when the app knows nothing yet.
DEFAULT_ORDER = {"chicken": 8.0, "mutton": 2.0, "paneer": 1.5, "curd": 3.0,
                 "onion": 4.0, "tomato": 1.5, "mixed_veg": 1.5}

SAFETY_BUFFER = 0.10  # order 10% above the expected need

# Everything whose stock the app tracks (rice and butter come in big packs, so they're counted, not ordered daily).
STOCK_INGREDIENTS = PLAN_INGREDIENTS + ["cream", "butter", "rice"]

# Prices for things no supplier in the demo sells (used only to cost new dish ideas).
OTHER_PRICES = {"rice": 95}

# Opening hours, and how a normal day's plates spread across them (lunch and dinner peaks).
HOURS = list(range(11, 24))
HOUR_WEIGHTS = {11: 2, 12: 8, 13: 13, 14: 10, 15: 4, 16: 1, 17: 2, 18: 4, 19: 10, 20: 17, 21: 16, 22: 9, 23: 4}
LUNCH_HOURS = range(11, 17)

# --- demo-only data ---------------------------------------------------------------

# Demo logins (made up). Change them in the Team screen, or set INVENZA_DEMO_LOGINS=0
# to hide the one-click demo buttons on the login page.
DEMO_ACCOUNTS = [
    {"username": "ravi", "name": "Ravi", "role": "owner", "password": "Biryani@Owner26"},
    {"username": "manju", "name": "Manju", "role": "chef", "password": "Biryani@Chef26"},
    {"username": "suresh", "name": "Suresh", "role": "worker", "password": "Biryani@Store26"},
]

# Closing stock count on Sunday night, before the demo day starts.
DEMO_OPENING_STOCK = {"chicken": 0.5, "mutton": 0.0, "paneer": 1.0, "curd": 2.0, "cream": 0.6, "butter": 1.2,
                      "onion": 5.5, "tomato": 0.8, "mixed_veg": 0.4, "rice": 18.0}

# Table bookings for the demo week (names are made up).
DEMO_RESERVATIONS = [
    (0, "13:00", "Kavya", 4, "T3", "Birthday lunch"),
    (0, "20:00", "Imran", 6, "T5", ""),
    (0, "20:30", "Deepa", 2, "T1", "Window seat"),
    (0, "21:00", "Office team (Arjun)", 10, "T6+T7", "Fixed menu, mostly chicken biryani"),
    (1, "20:00", "Farah", 4, "T2", ""),
    (3, "19:30", "IPL group (Naveen)", 12, "T6+T7+T8", "Match night, big screen"),
    (4, "20:30", "Lakshmi", 5, "T4", ""),
]

# Regional dishes the owner could add. Recipes in kg per plate; 'new' = things not stocked today;
# extra_cost = rough Rs per plate for spices, dal, ghee and anything else not in the recipe.
DISH_IDEAS = [
    {"name": "Paneer 65", "extra_cost": 8, "region": "South Indian starter, cousin of your Chicken 65", "price": 230,
     "recipe": {"paneer": 0.15, "curd": 0.03, "onion": 0.02}, "new": []},
    {"name": "Paneer Ghee Roast", "extra_cost": 15, "region": "Mangalorean style, vegetarian", "price": 270,
     "recipe": {"paneer": 0.15, "butter": 0.03, "curd": 0.02, "onion": 0.03}, "new": ["Byadgi chillies"]},
    {"name": "Donne Chicken Biryani", "extra_cost": 15, "region": "Bengaluru military-hotel style, served in areca-leaf cups",
     "price": 260, "recipe": {"chicken": 0.22, "rice": 0.15, "onion": 0.06, "curd": 0.03},
     "new": ["Seeraga samba rice", "areca-leaf cups"]},
    {"name": "Chicken Ghee Roast", "extra_cost": 15, "region": "Mangalorean", "price": 320,
     "recipe": {"chicken": 0.25, "butter": 0.04, "curd": 0.03, "onion": 0.04}, "new": ["Byadgi chillies"]},
    {"name": "Mutton Pepper Fry", "extra_cost": 8, "region": "Chettinad", "price": 400,
     "recipe": {"mutton": 0.2, "onion": 0.06}, "new": []},
    {"name": "Bisi Bele Bath", "extra_cost": 25, "region": "Karnataka classic", "price": 180,
     "recipe": {"rice": 0.1, "mixed_veg": 0.12, "tomato": 0.04}, "new": ["Toor dal", "bisi bele bath powder"]},
]

# Known ahead of time: the fictional IPL fixture list and rain forecast.
UPCOMING_EVENTS = [
    {"date": date(2026, 5, 21), "event": "ipl", "label": "IPL match night"},
]


def supplier_for(ingredient: str) -> list[str]:
    return [code for code, s in SUPPLIERS.items() if ingredient in s["prices"]]


def list_price(ingredient: str) -> float:
    """The cheapest list price for an ingredient (for costing; real bills may differ)."""
    prices = [s["prices"][ingredient] for s in SUPPLIERS.values() if ingredient in s["prices"]]
    return float(min(prices)) if prices else float(OTHER_PRICES.get(ingredient, 0))


def fmt_hour(h: int) -> str:
    """13 -> '1pm', 20 -> '8pm'."""
    return f"{h - 12 if h > 12 else h}{'pm' if h >= 12 else 'am'}"


def week_of(day: date) -> int:
    """Week number of the history, 1 to 9 (10 and up after the history ends)."""
    return (day - HISTORY_START).days // 7 + 1


def week_tag(day: date) -> str:
    return f"week-{week_of(day):02d}"


def as_of_for_week(week: int) -> date:
    """The last day the app 'knows about' when the replay slider is at `week`.

    Week 0 means the day before the history starts; the last week means today.
    """
    if week >= HISTORY_WEEKS:
        return DEMO_TODAY
    return HISTORY_START + timedelta(days=7 * week - 1)


def fmt_day(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]} {day.day} {day.strftime('%b')}"


def of_last(k: int, n: int, singular: str, plural: str | None = None) -> str:
    """'3 of the last 4 Fridays', 'each of the last 2 Fridays', 'the last Friday'."""
    plural = plural or singular + "s"
    if k == 0:  # of_last(0, 1) used to say "the last Friday", as if it had happened
        return f"none of the last {n} {plural}" if n > 1 else f"not the last {singular}"
    if n == 1:
        return f"the last {singular}"
    if k == n:
        return f"each of the last {n} {plural}"
    return f"{k} of the last {n} {plural}"
