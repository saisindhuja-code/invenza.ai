"""Logins, roles, and the v2 features: stock, rush hours, receiving, the buy list, orders, bookings."""

from datetime import date

import pytest
from conftest import make_settings, run
from fastapi.testclient import TestClient

from invenza import app as webapp
from invenza import catalog
from invenza.agent import Agent
from invenza.generator import generate
from invenza.service import KitchenService

PW = {a["username"]: a["password"] for a in catalog.DEMO_ACCOUNTS}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "load_settings", lambda: make_settings(tmp_path))
    with TestClient(webapp.app) as c:
        yield c


def login(c: TestClient, user: str) -> TestClient:
    r = c.post("/api/login", json={"username": user, "password": PW[user]})
    assert r.status_code == 200, r.text
    return c


# -- logins -------------------------------------------------------------------------------

def test_login_required_and_wrong_password(client):
    assert client.get("/api/state").status_code == 401
    assert client.get("/", follow_redirects=False).status_code == 303
    assert client.post("/api/login", json={"username": "ravi", "password": "nope"}).status_code == 401
    login(client, "ravi")
    assert client.get("/api/me").json()["role"] == "owner"
    client.post("/api/logout")
    assert client.get("/api/me").status_code == 401


def test_too_many_wrong_passwords_locks(client):
    for _ in range(5):
        client.post("/api/login", json={"username": "manju", "password": "wrong-one"})
    r = client.post("/api/login", json={"username": "manju", "password": PW["manju"]})
    assert r.status_code == 429


def test_passwords_are_hashed_and_cookies_signed(client):
    rows = webapp.svc.db.conn.execute("SELECT pw_hash FROM users").fetchall()
    assert rows and all(PW["ravi"].encode() not in bytes(r["pw_hash"]) for r in rows)
    login(client, "ravi")
    cookie = client.cookies.get("invenza_session")
    assert cookie and PW["ravi"] not in cookie

    def me_with(value):
        client.cookies.clear()
        client.cookies.set("invenza_session", value)
        return client.get("/api/me").status_code

    payload, sig = cookie.split(".")
    assert me_with(payload + "." + sig[::-1]) == 401           # a changed cookie is refused
    assert me_with(cookie) == 200
    client.post("/api/logout")
    assert me_with(cookie) == 401                              # logging out ends a kept copy too


# -- who sees what ------------------------------------------------------------------------

OWNER_ONLY = ["/api/plan", "/api/brief", "/api/lessons", "/api/suppliers", "/api/ideas", "/api/team", "/api/savings"]


def test_chef_sees_no_money(client):
    login(client, "manju")
    for path in OWNER_ONLY + ["/api/deliveries", "/api/buy-list"]:
        assert client.get(path).status_code == 403, path
    assert client.post("/api/reset-demo").status_code == 403
    assert client.post("/api/orders", json={"items": {"chicken_biryani": 1}}).status_code == 403
    pop = client.get("/api/popular").json()
    assert "revenue" not in pop and all("revenue" not in d for d in pop["dishes"])
    orders = client.get("/api/orders").json()
    assert "sales_today" not in orders and all("total" not in o for o in orders["orders"])
    assert all("price" not in m for m in orders["menu"])
    prep = client.get("/api/prep").json()
    assert prep["total_expected"] > 0 and "Rs" not in str(prep) and "₹" not in str(prep)
    state = client.get("/api/state").json()
    assert "memory" not in state and state["week"] == catalog.HISTORY_WEEKS
    # the kitchen can't replay the past
    assert client.get("/api/state?week=2").json()["week"] == catalog.HISTORY_WEEKS


def test_worker_sees_only_stores(client):
    login(client, "suresh")
    for path in OWNER_ONLY + ["/api/popular", "/api/rush", "/api/prep", "/api/orders", "/api/reservations", "/api/usage"]:
        assert client.get(path).status_code == 403, path
    stock = client.get("/api/stock").json()
    assert all(set(r) <= {"ingredient", "name", "unit", "left", "pending", "status", "runout", "days_cover"} for r in stock["rows"])
    assert all(r["status"] != "ok" or (r["days_cover"] is not None and r["days_cover"] < 3) for r in stock["rows"])
    d = client.get("/api/deliveries").json()
    assert d["rows"] and "price" in d["rows"][0]  # stores staff do see supplier rates
    buy = client.get("/api/buy-list").json()
    assert buy["lines"] and buy["messages"]
    assert "revenue" not in str(buy) and "lost" not in str(buy).lower()


def test_owner_sees_everything(client):
    login(client, "ravi")
    for path in OWNER_ONLY + ["/api/popular", "/api/rush", "/api/prep", "/api/orders", "/api/reservations",
                              "/api/usage", "/api/stock", "/api/deliveries", "/api/buy-list", "/api/memories"]:
        assert client.get(path).status_code == 200, path
    assert "revenue" in client.get("/api/popular").json()
    savings = client.get("/api/savings").json()
    assert "estimated_amount" in savings and "lines" in savings
    assert "not confirmed cash savings" in savings["disclaimer"]
    plan = client.get("/api/plan?weekday=Fri").json()
    chick = next(l for l in plan["lines"] if l["ingredient"] == "chicken")
    assert any(r.get("money") for r in chick["reasons"])


def test_owner_manages_team(client):
    login(client, "ravi")
    r = client.post("/api/team", json={"username": "asha", "name": "Asha", "role": "worker", "password": "short"})
    assert r.status_code == 400
    assert client.post("/api/team", json={"username": "asha", "name": "Asha", "role": "worker",
                                          "password": "Store@Asha26"}).status_code == 200
    assert client.post("/api/team/ravi/active", json={"active": False}).status_code == 400  # not yourself
    client.post("/api/team/asha/active", json={"active": False})
    assert client.post("/api/login", json={"username": "asha", "password": "Store@Asha26"}).status_code == 401


def test_note_author_is_the_logged_in_person(client):
    login(client, "manju")
    r = client.post("/api/remember", json={"text": "2 kg paneer phenk diya", "author": "Ravi (owner)"}).json()
    assert r["saved"]["author"] == "Manju (kitchen)" and r["saved"]["kind"] == "waste"


# -- receiving saves problems to memory ---------------------------------------------------

def test_short_late_bad_delivery_is_remembered(client):
    login(client, "suresh")
    rows = client.get("/api/deliveries").json()["rows"]
    paneer = next(r for r in rows if r["ingredient"] == "paneer")
    assert paneer["status"] == "pending" and paneer["checks"]
    before = len(run(webapp.svc.events(catalog.HISTORY_WEEKS)))
    r = client.post(f"/api/deliveries/{paneer['id']}/receive", json={
        "billed_qty": 1.5, "received_qty": 1.3, "arrived": "10:30", "quality": "bad", "note": "khatta tha"}).json()
    kinds = sorted(m["kind"] for m in r["remembered"])
    assert kinds == ["late_delivery", "quality", "short_weight"]
    assert all(m["author"] == "Suresh (stores)" for m in r["remembered"])
    assert len(run(webapp.svc.events(catalog.HISTORY_WEEKS))) == before + 3
    assert client.post(f"/api/deliveries/{paneer['id']}/receive", json={
        "billed_qty": 1.5, "received_qty": 1.5, "arrived": "10:30"}).status_code == 400  # only once
    # the paneer is now in stock
    login(client, "ravi")
    st = {x["ingredient"]: x for x in client.get("/api/stock").json()["rows"]}
    assert st["paneer"]["received"] == 1.3 and st["paneer"]["pending"] == 0


def test_buy_list_can_be_placed_once(client):
    login(client, "suresh")
    assert client.post("/api/buy-list/place").json()["placed"] > 0
    assert client.get("/api/buy-list").json()["placed"]
    assert client.post("/api/buy-list/place").status_code == 400


# -- orders and bookings ----------------------------------------------------------------------

def test_order_counts_as_sale_and_uses_stock(client):
    login(client, "ravi")
    st0 = {x["ingredient"]: x["used"] for x in client.get("/api/stock").json()["rows"]}
    sales0 = client.get("/api/orders").json()["sales_today"]
    o = client.post("/api/orders", json={"channel": "dine-in", "table_no": "T2", "items": {"chicken_biryani": 4}}).json()
    assert o["status"] == "new"
    assert client.get("/api/orders").json()["sales_today"] == sales0 + 4 * 280
    st1 = {x["ingredient"]: x["used"] for x in client.get("/api/stock").json()["rows"]}
    assert round(st1["chicken"] - st0["chicken"], 2) == 1.0
    # the kitchen moves it along, but can't serve or cancel
    login(client, "manju")
    assert client.post(f"/api/orders/{o['id']}/status", json={"status": "cooking"}).status_code == 200
    assert client.post(f"/api/orders/{o['id']}/status", json={"status": "cancelled"}).status_code == 403
    login(client, "ravi")
    assert client.post(f"/api/orders/{o['id']}/status", json={"status": "served"}).status_code == 400  # not ready yet
    client.post(f"/api/orders/{o['id']}/status", json={"status": "cancelled"})
    assert client.get("/api/orders").json()["sales_today"] == sales0
    assert client.post("/api/orders", json={"items": {"pizza": 1}}).status_code == 400


def test_bookings(client):
    login(client, "ravi")
    r = client.post("/api/reservations", json={"day": catalog.DEMO_TODAY.isoformat(), "time": "21:30",
                                               "name": "Test Guest", "phone": "98450 00000", "party": 3})
    assert r.status_code == 200
    assert client.post("/api/reservations", json={"day": "2026-05-01", "time": "21:30", "name": "X",
                                                  "party": 2}).status_code == 400  # in the past
    login(client, "manju")
    rows = client.get("/api/reservations").json()["rows"]
    assert rows and all("phone" not in x for x in rows)  # the kitchen gets covers, not phone numbers
    assert client.post("/api/reservations", json={"day": catalog.DEMO_TODAY.isoformat(), "time": "20:00",
                                                  "name": "X", "party": 2}).status_code == 403


# -- the numbers behind the new screens ----------------------------------------------------------

def test_hourly_sales_add_up_to_daily(history):
    total = {}
    for d, _, dish, n in history.hourly:
        total[(d, dish)] = total.get((d, dish), 0) + n
    assert all(total.get((d, dish), 0) == n for d, dish, n in history.sales)
    # nothing sells after chicken ran out
    fri = date(2026, 4, 17)
    assert all(h < 21 for d, h, dish, n in history.hourly if d == fri and dish == "chicken_biryani")


def test_history_is_unchanged_by_v2(history):
    """The extra data must not shift the 9-week story the tests and the doc are built on."""
    kinds = [e.kind for e in history.events]
    assert kinds.count("stockout") == 7 and kinds.count("quality") == 3 and kinds.count("sales_digest") == 9
    assert len(history.sales) == 315


def test_rush_hours_and_stock(svc):
    rush = run(svc.rush(9))
    assert rush["dinner_peak"]["label"] == "Fri 8pm"
    st = run(svc.stock())
    paneer = next(r for r in st["rows"] if r["ingredient"] == "paneer")
    assert paneer["status"] == "waiting" and paneer["runout"]  # the dairy hasn't come
    assert any("Basmati rice" in a["text"] for a in st["alerts"])


def test_supplier_scores_and_ideas(svc):
    sc = run(svc.scorecard(9))
    by = {s["code"]: s for s in sc["suppliers"]}
    assert by["A"]["verdict"] == "Reliable" and by["C"]["verdict"] == "Problem"
    assert by["B"]["quality"] == 2 and by["B"]["late"] == 5
    assert any("Sri Lakshmi" in a["title"] for a in sc["advice"])
    ideas = run(svc.ideas(9))["ideas"]
    assert ideas[0]["name"].startswith("Paneer")  # uses the paneer thrown away on Fridays
    assert any("Friday" in r["text"] for r in ideas[0]["reasons"])


def test_quality_note_is_understood():
    from invenza.notes import parse_note
    e = parse_note("Royal ka chicken smell kar raha tha, 1 kg wapas bheja", catalog.DEMO_TODAY)
    assert e.kind == "quality" and e.data["supplier"] == "B" and e.data["rejected_kg"] == "1"


def test_chat_tools_follow_the_role(svc):
    agent = Agent(svc)
    chef = {"username": "manju", "name": "Manju", "role": "chef"}
    worker = {"username": "suresh", "name": "Suresh", "role": "worker"}
    res, _ = run(agent.run_tool("weekly_brief", {}, 9, user=chef))
    assert "error" in res
    res, _ = run(agent.run_tool("plan_order", {"weekday": "Fri"}, 9, user=worker))
    assert "error" in res
    r = run(agent.reply("How was last week?", 9, user=chef))
    assert "₹" not in r["reply"]
    r = run(agent.reply("Kal kya kharidna hai?", 9, user=worker))
    assert r["tools"] == ["buy_list"] and "Tue 19 May" in r["reply"]
    r = run(agent.reply("2 kg paneer phenk diya", 9, user=chef))
    assert r["saved"][0]["author"] == "Manju (kitchen)"


def test_demo_day_is_seeded(svc):
    assert svc.db.stock_count(catalog.DEMO_TODAY)
    orders = svc.db.orders(catalog.DEMO_TODAY)
    assert orders and all(o["time"] < "19:00" for o in orders)
    assert {r["status"] for r in svc.db.purchase_orders(catalog.DEMO_TODAY)} == {"received", "pending"}


def test_live_clock_setting(tmp_path):
    s = KitchenService(make_settings(tmp_path))
    s.settings.clock = "13:15"
    assert s.now() == (13, 15)
    s.settings.clock = "live"
    assert 0 <= s.now()[0] <= 23


def test_generate_is_repeatable():
    a, b = generate(), generate()
    assert a.sales == b.sales and a.hourly == b.hourly


def test_rule_keeps_its_weekday_after_a_restart(svc, tmp_path):
    """The Friday rule must still be a Friday rule when memory is read back from disk (or Hindsight)."""
    reloaded = KitchenService(svc.settings)  # same data folder: memory comes from the saved file
    run(reloaded.startup())
    rule = next(e for e in run(reloaded.events(9)) if e.kind == "rule")
    assert rule.data["weekday"] == "Fri"
    tue = run(reloaded.plan(9, weekday=1))
    assert next(l for l in tue["lines"] if l["ingredient"] == "chicken")["supplier"]["code"] == "B"
    fri = run(reloaded.plan(9, weekday=4))
    assert next(l for l in fri["lines"] if l["ingredient"] == "chicken")["supplier"]["code"] == "A"


def test_logging_straight_back_in_after_logout_works(client):
    # Each login is a fresh token, so signing out never kills the next login (even in the same second).
    for _ in range(5):
        login(client, "ravi")
        assert client.get("/api/me").status_code == 200
        client.post("/api/logout")
        assert client.get("/api/me").status_code == 401
