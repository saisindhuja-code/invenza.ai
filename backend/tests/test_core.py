from datetime import date
from types import SimpleNamespace

from conftest import run

from invenza import catalog
from invenza.agent import Agent
from invenza.brief import inr, template_en, weekly_facts
from invenza.llm import invented_numbers
from invenza.memory import HindsightMemory, LocalMemory
from invenza.notes import parse_note

FRI = date(2026, 5, 22)


# -- the order: memory must change the answer, and say why ------------------------

def test_memory_changes_friday_chicken_order(svc):
    with_mem = run(svc.plan(9, weekday=4))
    without = run(svc.plan(9, weekday=4, use_memory=False))
    chick = next(l for l in with_mem["lines"] if l["ingredient"] == "chicken")
    chick0 = next(l for l in without["lines"] if l["ingredient"] == "chicken")
    assert with_mem["target"] == FRI.isoformat()
    assert chick["recommended"] > chick0["recommended"] > chick["usual"]
    assert chick["supplier"]["code"] == "A"          # owner's rule: not Royal on Fridays
    assert chick0["supplier"]["code"] == "B"         # sales-only picks the cheapest
    assert any("Ran out on 3 of the last 4 Fridays" in r["text"] for r in chick["reasons"])
    assert all(r["evidence"] for r in chick["reasons"])
    assert not chick0["reasons"]


def test_ipl_night_orders_more(svc):
    thu = run(svc.plan(9, weekday=3))
    assert thu["event"] and thu["event"]["event"] == "ipl"
    chick = next(l for l in thu["lines"] if l["ingredient"] == "chicken")
    assert any("match night" in r["text"] for r in chick["reasons"])


def test_replay_never_uses_future_memory(svc):
    p = run(svc.plan(1, weekday=4))              # remembers only the first week
    assert p["as_of"] == "2026-03-22"
    text = " ".join(r["text"] for l in p["lines"] for r in l["reasons"] + l["warnings"])
    assert "rule" not in text.lower()            # the rule is from 18 Apr
    assert "onion" not in text.lower()           # the price rise is from 4 May
    assert run(svc.plan(0, weekday=4))["memory_events"] == 0


def test_doc_example_week_matches(svc):
    fri = svc.db.sales_on(date(2026, 4, 17))
    assert fri["chicken_biryani"] > 0
    f = weekly_facts(svc.db, run(svc.events(9)), date(2026, 4, 19), date(2026, 4, 19))
    assert f["losses"][0]["money"] == 3920       # 14 chicken biryani turned away, as in the doc


# -- the Monday message ------------------------------------------------------------

def test_brief_numbers_add_up(svc):
    f = run(svc.brief(9))["facts"]
    assert f["week_end"] == "2026-05-17"
    assert round(f["total_lost"]) == round(sum(l["money"] for l in f["losses"]))
    text = template_en(f)
    assert inr(f["losses"][0]["money"]) in text
    assert "Do this week:" in text


def test_number_guard():
    facts = "You made ₹1.31 lakh and lost ₹5,048. Chicken ran out on 3 of the last 4 Fridays."
    assert not invented_numbers("Aapne ₹1.31 lakh kamaye, ₹5,048 ka nuksaan. 4 mein se 3 Friday.", facts)
    assert invented_numbers("You lost ₹6,000 last week.", facts) == {"6000"}
    assert invented_numbers("Lost ₹5,048, about 12% of sales.", facts) == {"12"}
    # a range built from real numbers is still made up; times and dates are fine
    assert invented_numbers("3-4 Fridays", facts) == {"3-4"}
    assert not invented_numbers("ran out at 8:25-9:05 on 2026-05-15", "8:25 9:05 2026-05-15")


def test_chat_number_guard_falls_back(svc):
    """If Groq keeps inventing numbers, the reply falls back to the built-in answer."""
    from types import SimpleNamespace as NS

    class FakeLLM:
        enabled = True

        def __init__(self):
            self.turn = 0

        async def complete(self, messages, tools=None, **kw):
            self.turn += 1
            if self.turn == 1:
                call = NS(id="c1", function=NS(name="plan_order", arguments='{"weekday": "Fri"}'))
                return NS(content="", tool_calls=[call])
            return NS(content="Order 99 kg chicken, 15-20 orders were lost.", tool_calls=None)

    svc.llm = FakeLLM()
    r = run(Agent(svc).reply("What should I order for Friday?", 9))
    assert "99" not in r["reply"] and "12.5" in r["reply"]
    assert r["tools"] == ["plan_order"] and "not found in memory" in r["note"]


def test_brief_wrong_number_is_corrected_or_rejected(svc):
    from types import SimpleNamespace as NS

    from invenza.brief import write_brief

    facts = run(svc.brief(9))["facts"]

    class FakeLLM:
        enabled = True

        def __init__(self, replies):
            self.replies = list(replies)

        async def complete(self, messages, **kw):
            return NS(content=self.replies.pop(0), tool_calls=None)

    good = "₹1.31 lakh kamaye. ₹4,040 ka nuksaan, 15 orders."
    out = run(write_brief(facts, "hinglish", FakeLLM(["₹4,048 ka nuksaan", good])))
    assert out["written_by"] == "llm" and out["text"] == good and "4048" in out["note"]

    out = run(write_brief(facts, "hi", FakeLLM(["₹4,048", "₹4,049"])))
    assert out["written_by"] == "template" and "₹4,040" in out["text"]

    # Asked for Kannada, got English twice: rejected even though the numbers are right.
    out = run(write_brief(facts, "kn", FakeLLM(["Lost ₹4,040.", "Lost ₹4,040."])))
    assert out["written_by"] == "template" and "Kannada" in out["note"]
    kn = "ರವಿ ಅವರೇ, ಕಳೆದ ವಾರ ₹4,040 ನಷ್ಟ."
    out = run(write_brief(facts, "kn", FakeLLM(["Lost ₹4,040.", kn])))
    assert out["written_by"] == "llm" and out["text"] == kn


def test_bad_tool_call_is_retried(svc):
    """Groq rejects a call to a tool that doesn't exist; the agent says so and the model tries again."""
    from types import SimpleNamespace as NS

    class FakeLLM:
        enabled = True

        def __init__(self):
            self.seen = []

        async def complete(self, messages, tools=None, **kw):
            self.seen.append(list(messages))
            n = len(self.seen)
            if n == 1:
                raise RuntimeError("Error code: 400 - tool call validation failed: attempted to call tool "
                                   "'ask_mem' which was not in request.tools")
            if n == 2:
                call = NS(id="c1", function=NS(name="plan_order", arguments='{"weekday": "Fri"}'))
                return NS(content="", tool_calls=[call])
            return NS(content="Order 12.5 kg chicken from Sri Lakshmi Poultry.", tool_calls=None)

    llm = FakeLLM()
    svc.llm = llm
    r = run(Agent(svc).reply("Friday ke liye kitna chicken?", 9))
    assert r["by"] == "groq" and r["tools"] == ["plan_order"] and "12.5" in r["reply"]
    hint = llm.seen[1][-1]
    assert hint["role"] == "system" and "ask_mem" in hint["content"] and "ask_memory" in hint["content"]


def test_missing_day_is_taken_from_the_question(svc):
    agent = Agent(svc)
    result, _ = run(agent.run_tool("plan_order", {}, 9, "Thursday ko IPL match hai, kya order karun?"))
    assert result["for"] == "Thu 21 May" and result["event"] == "IPL match night"
    result, _ = run(agent.run_tool("plan_order", {"weekday": "Saturday"}, 9))
    assert result["for"] == "Sat 23 May"


def test_inr():
    assert inr(950) == "₹950"
    assert inr(3920) == "₹3,920"
    assert inr(133240) == "₹1.33 lakh"
    assert inr(99999) == "₹99,999"


# -- understanding kitchen messages -----------------------------------------------

def test_parse_hinglish_notes():
    d = catalog.DEMO_TODAY
    e = parse_note("Chicken khatam 8:30 pe, 12 biryani orders mana kiye", d)
    assert e.kind == "stockout" and e.data["runout_time"] == "20:30" and e.data["lost_chicken_biryani"] == "12"
    e = parse_note("Royal se Friday ko chicken mat lo, Sri Lakshmi se lo", d)
    assert e.kind == "rule" and e.data["supplier_avoid"] == "B" and e.data["prefer"] == "A" and e.data["weekday"] == "Fri"
    e = parse_note("2 kg paneer phenk diya", d)
    assert e.kind == "waste" and e.data["qty"] == "2"
    e = parse_note("Paneer bill pe 3 kg, aaya 2.6 kg", d)
    assert e.kind == "short_weight" and e.data["billed_kg"] == "3" and e.data["received_kg"] == "2.6"
    e = parse_note("Royal chicken late aaya 9:50 pe", d)
    assert e.kind == "late_delivery" and e.data["arrived"] == "09:50" and e.data["minutes_late"] == "110"


# -- the chat, offline ---------------------------------------------------------------

def test_offline_agent_saves_and_plans(svc):
    agent = Agent(svc)
    before = len(run(svc.events(9)))
    r = run(agent.reply("Chicken khatam 8:30 pe, 12 biryani orders mana kiye", 9))
    assert r["tools"] == ["remember"] and r["saved"]
    assert len(run(svc.events(9))) == before + 1
    r = run(agent.reply("What should I order for Friday?", 9))
    assert r["tools"] == ["plan_order"] and "Sri Lakshmi" in r["reply"]
    r = run(agent.reply("How was last week?", 9))
    assert r["tools"] == ["weekly_brief"] and "₹" in r["reply"]
    r = run(agent.reply("why paneer waste?", 9))
    assert "paneer" in r["reply"].lower()


def test_new_note_is_not_visible_in_replay(svc):
    run(svc.remember("Chicken khatam 8:30 pe, 12 biryani orders mana kiye"))
    assert all(e.day <= svc.as_of(5) for e in run(svc.events(5)))


# -- the Hindsight adapter, against a fake client ---------------------------------

class FakeHindsight:
    """Stores what is retained and splits each item into two facts, as Hindsight may."""

    def __init__(self):
        self.units = []
        self.calls = []
        self.banks = SimpleNamespace(delete_bank=self._delete)

    async def _delete(self, bank_id):
        self.units = []

    async def acreate_bank(self, **kw):
        self.calls.append(("create", kw))

    async def aretain_batch(self, bank_id, items):
        self.calls.append(("retain", len(items)))
        for it in items:
            for part in ("a", "b"):
                self.units.append(SimpleNamespace(text=f"{it['content']} [{part}]", metadata=it["metadata"],
                                                  tags=it["tags"], fact_type="world"))

    def _match(self, tags):
        return [u for u in self.units if set(tags) & set(u.tags)]

    async def alist_memories(self, bank_id, limit, offset, tags, tags_match):
        self.calls.append(("list", tuple(tags), tags_match))
        found = self._match(tags)
        return SimpleNamespace(items=found[offset:offset + limit], total=len(found))

    async def arecall(self, bank_id, query, tags, tags_match, **kw):
        self.calls.append(("recall", tuple(tags), kw.get("types")))
        hits = [u for u in self._match(tags) if any(w in u.text.lower() for w in query.lower().split())]
        return SimpleNamespace(results=[SimpleNamespace(text=u.text, metadata=u.metadata, occurred_start=None,
                                                        mentioned_at=None) for u in hits])

    async def areflect(self, bank_id, query, tags, tags_match, **kw):
        self.calls.append(("reflect", tuple(tags), kw.get("fact_types")))
        return SimpleNamespace(text="Chicken runs out on Fridays.")


def test_hindsight_adapter(history, tmp_path):
    fake = FakeHindsight()
    mem = HindsightMemory("http://x", "k", "bank", LocalMemory(tmp_path / "m.json"), client=fake)
    run(mem.setup())
    run(mem.retain(history.events))
    assert ("retain", 20) in fake.calls

    live = run(mem.list_events(None))
    assert len(live) == len(history.events)          # two facts per item, de-duplicated by event_id

    as_of = catalog.as_of_for_week(3)
    past = run(mem.list_events(as_of))
    assert past and all(e.day <= as_of for e in past)
    list_call = [c for c in fake.calls if c[0] == "list"][-1]
    assert list_call[1] == ("week-01", "week-02", "week-03") and list_call[2] == "any_strict"

    hits = run(mem.recall("paneer", as_of))
    assert hits and all(h.day <= as_of for h in hits)
    assert [c for c in fake.calls if c[0] == "recall"][-1][2] == ["world", "experience"]
    assert run(mem.reflect("why", None)) == "Chicken runs out on Fridays."
    assert mem.status()["ok"]


def test_hindsight_failure_falls_back_to_mirror(history, tmp_path):
    class Broken(FakeHindsight):
        async def alist_memories(self, **kw):
            raise ConnectionError("down")

    mem = HindsightMemory("http://x", "k", "bank", LocalMemory(tmp_path / "m.json"), client=Broken())
    run(mem.retain(history.events))
    assert len(run(mem.list_events(None))) == len(history.events)
    assert not mem.status()["ok"] and "down" in mem.status()["detail"]


def test_looping_reply_is_caught(svc):
    from types import SimpleNamespace as NS

    from invenza.llm import looks_broken

    assert looks_broken("Ran out on 3 of the last 4 Fridays, about 15 orders each time (Rs 4,120 of " * 6)
    loop = "You keep running out because the order is too small on busy nights and " * 6  # real words, no numbers
    assert not looks_broken("Order 12.5 kg chicken from Sri Lakshmi Poultry.\nIt ran out on 3 of the last 4 Fridays.")

    class FakeLLM:
        enabled = True

        async def complete(self, messages, tools=None, **kw):
            return NS(content=loop, tool_calls=None)

    svc.llm = FakeLLM()
    r = run(Agent(svc).reply("Why do we keep running out of chicken on Fridays?", 9))
    assert "garbled" in r["note"] and "busy nights and you keep" not in r["reply"]


# -- running as several server copies (Vercel) -------------------------------------------

def test_login_works_on_any_server_copy(tmp_path):
    from dataclasses import replace

    from conftest import make_settings
    from invenza.service import KitchenService

    pw = {a["username"]: a["password"] for a in catalog.DEMO_ACCOUNTS}
    copies = []
    for name in ("a", "b"):
        s = KitchenService(replace(make_settings(tmp_path / name), session_secret="same-secret"))
        run(s.startup())
        copies.append(s)
    a, b = copies
    assert a.auth.check_password("manju", pw["manju"])
    token = a.auth.start_session("manju")
    assert b.auth.session_user(token)["role"] == "chef"           # a different copy, its own database
    other = KitchenService(replace(make_settings(tmp_path / "c"), session_secret="another-secret"))
    run(other.startup())
    assert other.auth.session_user(token) is None                  # signed with a different key
    a.auth.set_password("manju", "a-new-password-1")
    assert a.auth.session_user(token) is None                      # a new password ends old logins
    a.auth.set_active("suresh", False)
    assert a.auth.session_user(a.auth.start_session("suresh")) is None


def test_fresh_copy_keeps_hindsight_memory(history, tmp_path):
    from conftest import make_settings
    from invenza.service import KitchenService

    fake = FakeHindsight()
    run(HindsightMemory("http://x", "k", "bank", LocalMemory(tmp_path / "old.json"), client=fake).retain(history.events))
    units = len(fake.units)
    fake.calls.clear()

    mem = HindsightMemory("http://x", "k", "bank", LocalMemory(tmp_path / "new" / "m.json"), client=fake)
    svc = KitchenService(make_settings(tmp_path / "new"), memory=mem)
    run(svc.startup())
    out = run(svc.load_demo_if_empty())
    assert out and svc.db.last_sales_day()                         # the empty database was filled
    assert len(fake.units) == units                                # Hindsight was not wiped...
    assert not [c for c in fake.calls if c[0] == "retain"]         # ...or sent everything again
    assert len(run(mem.list_events(None))) == len(history.events)
    assert run(svc.load_demo_if_empty()) is None                   # already filled: nothing to do

    empty = FakeHindsight()
    svc2 = KitchenService(make_settings(tmp_path / "empty"),
                          memory=HindsightMemory("http://x", "k", "bank", LocalMemory(tmp_path / "e.json"), client=empty))
    run(svc2.startup())
    run(svc2.load_demo_if_empty())
    assert [c for c in empty.calls if c[0] == "retain"]            # an empty bank gets the demo memories


def test_vercel_settings(monkeypatch):
    import tempfile
    from pathlib import Path

    from invenza.config import load_settings

    for key in ("INVENZA_DATA_DIR", "INVENZA_SECURE_COOKIES", "INVENZA_SECRET"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("VERCEL", "1")
    s = load_settings()
    assert s.data_dir == Path(tempfile.gettempdir()) / "invenza" and s.secure_cookies
    monkeypatch.delenv("VERCEL")
    s = load_settings()
    assert s.data_dir.name == "data" and not s.secure_cookies
