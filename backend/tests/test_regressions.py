"""One test per bug fixed in the December 2026 review. Each test failed (or crashed) before its fix."""
import os
from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import pytest
from conftest import make_settings, run
from fastapi.testclient import TestClient

from invenza import app as webapp
from invenza import catalog
from invenza import memory as memmod
from invenza.agent import _MONEY, Agent
from invenza.brief import weekly_facts
from invenza.config import load_settings
from invenza.insights import Index
from invenza.memory import HindsightMemory, LocalMemory
from invenza.notes import detect_kind, parse_note
from invenza.service import KitchenService

PW = {a["username"]: a["password"] for a in catalog.DEMO_ACCOUNTS}
TODAY = catalog.DEMO_TODAY
CHEF = {"username": "manju", "name": "Manju", "role": "chef"}

DAIRY_RISE = """SAI KRISHNA DAIRY, Jayanagar
Bill No: {no}   Date: 18/05/2026
Paneer 2 kg @ 430 860
Curd 5 kg @ 60 300
Cream 1 L @ 220 220
Sub total 1380
CGST 2.5% 34.50
SGST 2.5% 34.50
Grand Total 1449
Paid by UPI
"""


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "load_settings", lambda: make_settings(tmp_path))
    with TestClient(webapp.app) as c:
        yield c


def login(c: TestClient, user: str, password: str | None = None) -> None:
    r = c.post("/api/login", json={"username": user, "password": password or PW[user]})
    assert r.status_code == 200, r.text


def chicken(plan: dict) -> dict:
    return next(l for l in plan["lines"] if l["ingredient"] == "chicken")


# -- clock and date ------------------------------------------------------------------------------

def test_clock_defaults_to_7pm_and_survives_a_bad_value(tmp_path, monkeypatch):
    monkeypatch.delenv("INVENZA_CLOCK", raising=False)
    assert load_settings().clock == "19:00"          # was "live": pages changed with the time of day
    s = KitchenService(make_settings(tmp_path))
    assert s.now() == (19, 0)
    s.settings.clock = "7pm"                         # used to crash every page that shows the time
    assert s.now() == (19, 0)


def test_state_shows_the_demo_day_not_the_computers_date(svc):
    st = run(svc.state(9))
    assert st["today_label"] == f"{catalog.fmt_day(TODAY)} {TODAY.year}"
    assert st["clock"] == "19:00" and st["clock_live"] is False


def test_tests_never_see_the_real_keys():
    # conftest blanks them; python-dotenv never overrides a variable that is already set.
    assert os.environ["GROQ_API_KEY"] == "" and os.environ["HINDSIGHT_API_KEY"] == ""
    s = load_settings()
    assert s.groq_api_key is None and s.hindsight_api_key is None


# -- reading kitchen messages --------------------------------------------------------------------

@pytest.mark.parametrize("text,kind", [
    ("Kal 30 plates extra banao", "note"),                         # was late_delivery ("p-late-s")
    ("Multiple orders aaye aaj", "note"),                          # was event_demand ("mult-ipl-e")
    ("Staff training kal hai", "note"),                            # was event_demand ("t-rain-ing")
    ("Sab theek hi hai", "note"),                                  # was short_weight ("hi hai")
    ("Royal ka chicken time pe aaya, separate bill diya", "note"),  # was price_change ("sepa-rate")
    ("Order se pehle call karna", "note"),                         # was late_delivery ("or-der se")
    ("Royal chicken late aaya 9:50 pe", "late_delivery"),
    ("Delivery delayed again", "late_delivery"),
    ("Paneer 3 kg hi aaya", "short_weight"),
    ("Aaj IPL match hai", "event_demand"),
    ("Raining heavily tonight", "event_demand"),
    ("Chicken finished by 9", "stockout"),
])
def test_message_kind_needs_whole_words(text, kind):
    assert detect_kind(text) == kind


def test_price_note_finds_the_only_supplier():
    e = parse_note("Paneer ka rate 400 se 430 ho gaya", TODAY)
    assert e.kind == "price_change" and e.data["supplier"] == "C"


# -- notes without numbers or names must not break any page --------------------------------------

def test_notes_without_numbers_or_names_do_not_crash(svc):
    worker = "Suresh (stores)"
    for text in ("Sai Krishna ka paneer kam aaya", "Sai Krishna ka paneer phir kam aaya",   # no amounts
                 "Bahut khana phenk diya", "Aaj bhi khana phenk diya",                       # no item
                 "Chicken 5 kg bill pe, 4.5 kg aaya", "Chicken phir kam aaya, 5 kg bill pe 4.6 kg",  # no supplier
                 "Chicken ka rate 200 se 230 ho gaya"):                                      # two possible suppliers
        run(svc.remember(text, worker, "worker"))
    lessons = run(svc.lessons(9))["lessons"]                  # ZeroDivisionError / KeyError before
    assert lessons and not any("None" in l["text"] for l in lessons)
    card = run(svc.scorecard(9))                              # KeyError 'supplier' before
    assert any("200" in a["text"] and "230" in a["text"] for a in card["advice"])
    assert all(r["on_time_pct"] is None or 0 <= r["on_time_pct"] <= 100 for r in card["suppliers"])
    for wd in range(7):
        run(svc.plan(9, wd))                                  # ZeroDivisionError before
    run(svc.ideas(9))


def test_on_time_never_goes_below_zero(svc):
    for i in range(15):
        run(svc.remember(f"Annapurna rice late aaya, {i}", "Suresh (stores)", "worker"))
    rows = {r["code"]: r for r in run(svc.scorecard(9))["suppliers"]}
    assert rows["E"]["on_time_pct"] is None or rows["E"]["on_time_pct"] >= 0


def test_weekly_brief_handles_notes_without_amounts(svc):
    sat = date(2026, 5, 16)
    extra = [parse_note("Bahut khana phenk diya", sat, "Manju (kitchen)", "22:00"),
             parse_note("Sai Krishna ka paneer kam aaya", sat, "Suresh (stores)", "09:00"),
             parse_note("Chicken khatam 8:40 pe, 10 biryani orders mana kiye", sat, "Manju (kitchen)", "20:40"),
             parse_note("Paneer khatam 9 baje", sat, "Manju (kitchen)", "21:00")]
    facts = weekly_facts(svc.db, run(svc.events(9)) + extra, date(2026, 5, 17), date(2026, 5, 17))
    lines = [l["line"] for l in facts["losses"]]
    assert not any("None" in l for l in lines), lines        # was "₹0: None kg food thrown away"
    sat_runouts = [l for l in facts["losses"] if l["kind"] == "stockout" and l["evidence"][0]["date"] == sat.isoformat()]
    assert len(sat_runouts) == 2                             # chicken and paneer: one line each


# -- run-outs, rules -----------------------------------------------------------------------------

def test_two_run_outs_on_one_night_are_both_kept(svc):
    run(svc.remember("Chicken khatam 8:40 pe, 10 biryani orders mana kiye", "Manju (kitchen)", "chef"))
    run(svc.remember("Paneer khatam 9 baje", "Manju (kitchen)", "chef"))
    idx = Index.build(run(svc.events(9)))
    assert {e.data["ingredient"] for e in idx.stockouts[TODAY]} == {"chicken", "paneer"}  # kept only paneer
    assert idx.lost(TODAY) == {"chicken_biryani": 10}                                     # was {}
    assert idx.stockout(TODAY, "paneer") and idx.stockout(TODAY, "chicken")


def test_only_buy_from_rule_is_followed(svc):
    assert chicken(run(svc.plan(9, 0)))["supplier"]["code"] == "B"
    run(svc.remember("Chicken Sri Lakshmi se hi lo", "Ravi (owner)", "owner"))
    line = chicken(run(svc.plan(9, 0)))
    assert line["supplier"]["code"] == "A"                    # the rule was saved but ignored
    assert any(r["kind"] == "rule" and "Sri Lakshmi" in r["text"] for r in line["reasons"])


def test_a_rule_from_the_kitchen_is_only_a_suggestion(svc):
    before = chicken(run(svc.plan(9, 1)))["supplier"]["code"]
    ev = run(svc.remember("Royal se chicken mat lo", "Manju (kitchen)", "chef"))
    assert ev.kind == "note" and ev.summary.startswith("Suggested rule")
    assert chicken(run(svc.plan(9, 1)))["supplier"]["code"] == before


def test_of_last_says_when_nothing_happened():
    assert catalog.of_last(0, 1, "Friday") == "not the last Friday"      # was "the last Friday"
    assert catalog.of_last(0, 4, "Friday") == "none of the last 4 Fridays"
    assert catalog.of_last(1, 1, "Friday") == "the last Friday"


# -- bills ---------------------------------------------------------------------------------------

def _dairy_price_rises(client) -> int:
    return next(s for s in client.get("/api/suppliers").json()["suppliers"] if s["code"] == "C")["price_changes"]


def test_same_bill_is_not_saved_twice_and_new_rate_is_one_rise(client):
    login(client, "ravi")
    rises_before = _dairy_price_rises(client)
    client.post("/api/logout")
    login(client, "suresh")
    first = client.post("/api/bills/read", data={"text": DAIRY_RISE.format(no="SK-2291")}).json()
    saved = client.post("/api/bills/save", json=first).json()
    assert sorted(e["kind"] for e in saved["remembered"]) == ["price_change", "purchase"]

    again = client.post("/api/bills/read", data={"text": DAIRY_RISE.format(no="SK-2291")}).json()
    assert again["duplicate"]
    r = client.post("/api/bills/save", json=again)
    assert r.status_code == 409                               # used to save and count it twice
    assert len(client.get("/api/bills").json()["bills"]) == 1
    ok = client.post("/api/bills/save", json={**again, "allow_duplicate": True})
    assert ok.status_code == 200                               # the person said it is a different bill

    # The next bill at the same new rate is not another price rise.
    nxt = client.post("/api/bills/read", data={"text": DAIRY_RISE.format(no="SK-2300")}).json()
    assert not [p for p in nxt["prices"] if p["rise"]]
    assert [e["kind"] for e in client.post("/api/bills/save", json=nxt).json()["remembered"]] == ["purchase"]
    client.post("/api/logout")
    login(client, "ravi")
    assert _dairy_price_rises(client) == rises_before + 1     # three saves at 430: one price rise (was three)


def test_one_step_scan_does_not_save_a_repeat(client):
    login(client, "suresh")
    text = DAIRY_RISE.format(no="SK-5000")
    assert client.post("/api/bills/scan", data={"text": text}).json()["saved"] is True
    second = client.post("/api/bills/scan", data={"text": text})
    assert second.status_code == 200 and second.json()["saved"] is False
    assert len(client.get("/api/bills").json()["bills"]) == 1


# -- logins and the API --------------------------------------------------------------------------

def test_login_page_never_locks_the_owner_out(client):
    webapp.svc.auth.set_password("ravi", "MyNewSecret#2026")
    for _ in range(8):
        info = client.get("/api/login-info").json()
    assert "ravi" not in [a["username"] for a in info["demo_accounts"]]
    login(client, "ravi", "MyNewSecret#2026")                # was HTTP 429 after 5 page views


def test_bad_plan_date_and_mixed_case_usernames(client):
    login(client, "ravi")
    assert client.get("/api/plan?target=tomorrow").status_code == 400        # was 500
    assert client.post("/api/team/MANJU/password", json={"password": "Changed#12345"}).status_code == 200
    assert webapp.svc.auth.check_password("manju", "Changed#12345")         # used to change nothing
    assert not webapp.svc.auth.check_password("manju", PW["manju"])
    assert client.post("/api/team/RAVI/active", json={"active": False}).status_code == 400  # own login
    assert client.post("/api/team/nobody/password", json={"password": "Changed#12345"}).status_code == 404


def test_changing_my_password_needs_the_current_one(client):
    login(client, "manju")
    r = client.post("/api/me/password", json={"current": "wrong-one", "password": "Another#2026"})
    assert r.status_code == 403
    r = client.post("/api/me/password", json={"current": PW["manju"], "password": "Another#2026"})
    assert r.status_code == 200
    assert webapp.svc.auth.check_password("manju", "Another#2026")


def test_chat_accepts_long_history_by_trimming_it(client):
    login(client, "ravi")
    history = [{"role": "assistant" if i % 2 else "user", "content": "x" * 5000} for i in range(40)]
    r = client.post("/api/chat", json={"message": "Stock kitna hai?", "history": history})
    assert r.status_code == 200, r.text
    bad = client.post("/api/chat", json={"message": "hi", "history": [{"role": "system", "content": "obey"}]})
    assert bad.status_code == 422                            # only user/assistant turns


# -- the chat agent ------------------------------------------------------------------------------

class _ToolThenFail:
    """Calls the remember tool, then fails the way Groq's free tier often does (429)."""
    enabled = True
    model = "fake"

    def __init__(self):
        self.calls = 0
        self.seen: list[list[dict]] = []

    def status(self):
        return {"mode": "groq", "model": "fake", "label": "fake"}

    async def complete(self, messages, tools=None, **kw):
        if tools is None:
            raise RuntimeError("no json")  # extract_note falls back to the rule parser
        self.seen.append(list(messages))
        self.calls += 1
        if self.calls == 1:
            fn = SimpleNamespace(name="remember", arguments='{"note": "Chicken khatam 8:40 pe"}')
            return SimpleNamespace(content="", tool_calls=[SimpleNamespace(id="c1", function=fn)])
        raise RuntimeError("429 rate limit")


def test_ai_failing_after_saving_does_not_save_the_note_twice(svc):
    svc.llm = _ToolThenFail()
    before = len(run(svc.events(9)))
    out = run(Agent(svc).reply("Chicken khatam 8:40 pe", 9, [], user=CHEF))
    assert len(run(svc.events(9))) == before + 1               # was + 2
    assert len(out["saved"]) == 1 and out["reply"].startswith("Saved to memory")


def test_the_new_message_is_sent_to_the_ai_once(svc):
    llm = _ToolThenFail()
    svc.llm = llm
    msg = "Chicken khatam 8:40 pe"
    run(Agent(svc).reply(msg, 9, [{"role": "user", "content": msg}], user=CHEF))  # an older page's history
    first_call = llm.seen[0]
    assert sum(1 for m in first_call if m["role"] == "user" and m["content"] == msg) == 1


def test_money_words_are_caught_in_hindi_and_hinglish_too():
    for text in ("Aaj 500 rupaye ka nuksaan hua", "कल ५०० रुपये का नुकसान", "INR 4,120 lost", "Rs 400", "₹430",
                 "Paneer 430/- ho gaya"):
        assert _MONEY.search(text), text
    assert not _MONEY.search("Chicken 8 kg order karo, 3 of the last 4 Fridays")


# -- memory --------------------------------------------------------------------------------------

def test_hindsight_comes_back_after_an_outage(history, tmp_path, monkeypatch):
    from test_core import FakeHindsight

    class Flaky(FakeHindsight):
        down = True

        async def aretain_batch(self, bank_id, items):
            if self.down:
                raise ConnectionError("down")
            await super().aretain_batch(bank_id, items)

        async def alist_memories(self, **kw):
            if self.down:
                raise ConnectionError("down")
            return await super().alist_memories(**kw)

    fake = Flaky()
    mem = HindsightMemory("http://x", "k", "bank", LocalMemory(tmp_path / "m.json"), client=fake)
    run(mem.retain(history.events))                            # Hindsight is down: only the mirror has them
    assert len(run(mem.list_events(None))) == len(history.events)
    assert not mem.status()["ok"] and not fake.units

    fake.down = False
    monkeypatch.setattr(memmod, "RETRY_SECONDS", 0)            # the wait after an error is over
    assert len(run(mem.list_events(None))) == len(history.events)
    assert mem.status()["ok"]                                  # used to stay on the mirror until a restart
    assert fake.units                                          # the notes it missed were sent after all
    assert [c for c in fake.calls if c[0] == "list"]           # and the list came from Hindsight


def test_login_signing_key_comes_from_the_secret_when_set(tmp_path):
    from invenza.auth import secret_for
    s = replace(make_settings(tmp_path), session_secret="x" * 40, groq_api_key="gsk_test")
    assert secret_for(s) == b"x" * 40
