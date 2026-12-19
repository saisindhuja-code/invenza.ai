"""Checking a note before it is saved, and fixing or deleting a memory afterwards."""
import json
from types import SimpleNamespace

import pytest
from conftest import make_settings, run
from fastapi.testclient import TestClient

from invenza import app as webapp
from invenza import catalog
from invenza import memory as memmod
from invenza.memory import HindsightMemory, LocalMemory
from invenza.notes import build_event, clean_data, describe

PW = {a["username"]: a["password"] for a in catalog.DEMO_ACCOUNTS}
TODAY = catalog.DEMO_TODAY
OWNER = {"username": "ravi", "name": "Ravi", "role": "owner"}
CHEF = {"username": "manju", "name": "Manju", "role": "chef"}
RUNOUT = "Chicken khatam 8:30 pe, 12 biryani orders mana kiye"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "load_settings", lambda: make_settings(tmp_path))
    with TestClient(webapp.app) as c:
        yield c


def login(c: TestClient, user: str) -> None:
    c.cookies.clear()
    assert c.post("/api/login", json={"username": user, "password": PW[user]}).status_code == 200


def feed(c: TestClient) -> list[dict]:
    return c.get("/api/memories?limit=60").json()["memories"]


def chicken(plan: dict) -> dict:
    return next(l for l in plan["lines"] if l["ingredient"] == "chicken")


# -- the shape of a note ------------------------------------------------------------------------

def test_summary_is_written_from_the_details_in_the_right_unit():
    assert describe("waste", {"ingredient": "cream", "qty": "1.5"}) == "1.5 L cream thrown away."
    assert describe("short_weight", {"ingredient": "paneer", "supplier": "C", "billed_kg": "3", "received_kg": "2.6"}) \
        == "Billed 3 kg paneer from Sai Krishna Dairy but only 2.6 kg arrived."
    assert describe("stockout", {"ingredient": "chicken", "runout_time": "20:30", "lost_chicken_biryani": "12",
                                 "lost_chicken_65": "4"}) \
        == "Chicken ran out at 20:30; about 12 chicken biryani and 4 Chicken 65 orders turned away."
    assert describe("rule", {"supplier_avoid": "B", "ingredient": "any", "weekday": "Fri"}) \
        == "Owner's rule: do not buy anything from Royal Chicken Centre on Fridays."


@pytest.mark.parametrize("kind,data,says", [
    ("short_weight", {"ingredient": "paneer", "billed_kg": "2", "received_kg": "3"}, "can't be more"),
    ("late_delivery", {"supplier": "B", "arrived": "9.50am"}, "time like"),
    ("quality", {"supplier": "Z"}, "supplier from the list"),
    ("rule", {"supplier_avoid": "A", "prefer": "A"}, "same supplier"),
    ("rule", {"ingredient": "chicken"}, "needs a supplier"),
    ("stockout", {"runout_time": "20:30"}, "what ran out"),
    ("waste", {"ingredient": "paneer", "qty": "lots"}, "number"),
    ("bogus", {}, "kind of note"),
])
def test_a_wrong_detail_is_refused_with_a_reason(kind, data, says):
    with pytest.raises(ValueError, match=says):
        clean_data(kind, data)


def test_details_a_kind_cannot_hold_are_dropped_and_late_minutes_worked_out():
    out = clean_data("late_delivery", {"supplier": "B", "arrived": "9:50", "qty": "4", "minutes_late": "999"})
    assert out == {"supplier": "B", "arrived": "09:50", "due": "08:00", "minutes_late": "110"}


def test_what_the_ai_reads_is_checked_and_summarised_by_the_app(svc):
    class FakeLLM:
        enabled = True

        async def complete(self, messages, **kw):
            return SimpleNamespace(content=json.dumps({
                "kind": "stockout", "ingredient": "gold", "runout_time": "8.30pm", "lost_chicken_biryani": "12",
                "summary": "Chicken ran out and 500 orders were lost."}), tool_calls=None)

    svc.llm = FakeLLM()
    ev = run(svc.preview_note(RUNOUT))
    assert ev.data["ingredient"] == "chicken"           # "gold" isn't an item: the parser's reading stays
    assert ev.data["runout_time"] == "20:30"            # "8.30pm" isn't a time the planner reads
    assert "500" not in ev.summary and ev.summary == describe("stockout", ev.data)


# -- check before saving ------------------------------------------------------------------------

def test_preview_saves_nothing(client):
    login(client, "manju")
    before = len(feed(client))
    r = client.post("/api/notes/preview", json={"text": RUNOUT})
    assert r.status_code == 200
    draft = r.json()["draft"]
    assert draft["kind"] == "stockout" and draft["data"]["lost_chicken_biryani"] == "12"
    assert draft["summary"].startswith("Chicken ran out at 20:30")
    assert len(feed(client)) == before


def test_a_fixed_preview_is_saved_as_fixed(client):
    login(client, "manju")
    text = "Bahut khana phenk diya aaj"
    draft = client.post("/api/notes/preview", json={"text": text}).json()["draft"]
    assert draft["kind"] == "waste" and "ingredient" not in draft["data"]   # the parser couldn't tell what
    r = client.post("/api/remember", json={"text": text, "kind": "waste", "data": {"ingredient": "rice", "qty": 3}})
    assert r.status_code == 200
    item = r.json()["item"]
    assert item["summary"] == "3 kg basmati rice thrown away." and item["note"] == text
    assert item["author"] == "Manju (kitchen)" and item["can_edit"] and item["can_delete"]
    assert feed(client)[-1]["event_id"] == item["event_id"]


def test_a_saved_preview_with_a_bad_detail_is_refused(client):
    login(client, "manju")
    r = client.post("/api/remember", json={"text": "x khatam", "kind": "stockout", "data": {"ingredient": "gold"}})
    assert r.status_code == 400 and "list" in r.json()["detail"]


def test_a_checked_rule_from_the_kitchen_is_still_only_a_suggestion(svc):
    before = chicken(run(svc.plan(9, 1)))["supplier"]["code"]
    ev = run(svc.save_checked("Royal se chicken mat lo", "rule", {"supplier_avoid": "B", "ingredient": "chicken"},
                              "Manju (kitchen)", "chef"))
    assert ev.kind == "note" and ev.summary.startswith("Suggested rule (needs the owner)")
    assert chicken(run(svc.plan(9, 1)))["supplier"]["code"] == before


def test_the_chefs_form_offers_only_kitchen_kinds(client):
    login(client, "manju")
    kinds = [k for k, _ in client.get("/api/notes/fields").json()["kinds"]]
    assert "rule" not in kinds and "price_change" not in kinds and "stockout" in kinds


# -- fixing and deleting ------------------------------------------------------------------------

def test_editing_a_rule_changes_the_order_and_deleting_it_undoes_it(svc):
    assert chicken(run(svc.plan(9, 0)))["supplier"]["code"] == "B"
    rule = run(svc.remember("Chicken Sri Lakshmi se hi lo", "Ravi (owner)", "owner"))
    assert chicken(run(svc.plan(9, 0)))["supplier"]["code"] == "A"

    fixed = run(svc.edit_memory(rule.event_id, "rule", {"prefer": "B", "ingredient": "chicken"}, OWNER))
    assert fixed.event_id == rule.event_id and fixed.note == rule.note and fixed.author == rule.author
    assert fixed.summary == "Owner's rule: buy chicken from Royal Chicken Centre."
    assert fixed.data["edited_by"] == "Ravi (owner)"
    evs = run(svc.events(catalog.HISTORY_WEEKS))
    assert [e.summary for e in evs if e.event_id == rule.event_id] == [fixed.summary]   # replaced, not added

    run(svc.delete_memory(rule.event_id, OWNER))
    assert all(e.event_id != rule.event_id for e in run(svc.events(catalog.HISTORY_WEEKS)))
    assert chicken(run(svc.plan(9, 0)))["supplier"]["code"] == "B"


def test_an_edit_keeps_details_the_form_does_not_show(svc):
    old = next(e for e in run(svc.events(catalog.HISTORY_WEEKS)) if e.kind == "waste" and e.data.get("reason"))
    new = run(svc.edit_memory(old.event_id, "waste", {"ingredient": old.data["ingredient"], "qty": "9"}, OWNER))
    assert new.data["reason"] == old.data["reason"] and new.data["qty"] == "9"


def test_who_may_change_what(client):
    login(client, "manju")
    mine = client.post("/api/remember", json={"text": RUNOUT}).json()["item"]
    login(client, "suresh")
    worker_note = client.post("/api/remember", json={"text": "Royal chicken late aaya 9:50 pe"}).json()["item"]
    assert client.put(f"/api/memories/{mine['event_id']}", json={"kind": "note", "data": {}}).status_code in (403, 404)

    login(client, "manju")
    items = {m["event_id"]: m for m in feed(client)}
    assert items[mine["event_id"]]["can_edit"]
    old = next(m for m in items.values() if m["event_id"] != mine["event_id"])
    assert not old["can_edit"] and not old["can_delete"]                  # history, or someone else's
    assert client.put(f"/api/memories/{old['event_id']}", json={"kind": "note", "data": {}}).status_code == 403
    assert client.delete(f"/api/memories/{old['event_id']}").status_code == 403
    assert client.put(f"/api/memories/{worker_note['event_id']}", json={"kind": "note", "data": {}}).status_code == 403
    r = client.put(f"/api/memories/{mine['event_id']}", json={"kind": "rule", "data": {"supplier_avoid": "B"}})
    assert r.status_code == 400 and "owner" in r.json()["detail"]        # a chef can't edit a note into a rule

    login(client, "ravi")
    r = client.put(f"/api/memories/{mine['event_id']}", json={"kind": "stockout",
                                                              "data": {**mine["data"], "runout_time": "21:15"}})
    assert r.status_code == 200 and "21:15" in r.json()["item"]["summary"]
    assert r.json()["item"]["author"] == "Manju (kitchen)" and r.json()["item"]["edited_by"] == "Ravi (owner)"


def test_a_worker_sees_and_can_fix_their_own_plain_note(client):
    login(client, "suresh")
    item = client.post("/api/remember", json={"text": "Godown ki chaabi Raju ke paas hai"}).json()["item"]
    assert item["kind"] == "note"
    assert any(m["event_id"] == item["event_id"] and m["can_edit"] for m in feed(client))
    assert client.delete(f"/api/memories/{item['event_id']}").status_code == 200
    assert client.delete(f"/api/memories/{item['event_id']}").status_code == 404


def test_memories_made_from_a_bill_are_not_edited_by_hand(svc):
    from invenza.memory import MemoryEvent
    ev = MemoryEvent(event_id=f"{TODAY}-purchase-bill-x", day=TODAY, kind="purchase", note="Bill 12",
                     summary="Bought from Sai Krishna Dairy.", author="Suresh (stores)", time="10:00",
                     data={"supplier": "C", "source": "bill-scan"})
    run(svc.memory.retain([ev]))
    assert svc.memory_rights(ev, OWNER) == (False, True)
    assert svc.memory_rights(ev, {"username": "suresh", "name": "Suresh", "role": "worker"}) == (False, False)
    with pytest.raises(PermissionError):
        run(svc.edit_memory(ev.event_id, "note", {}, OWNER))
    run(svc.delete_memory(ev.event_id, OWNER))
    assert run(svc.find_memory(ev.event_id)) is None


def test_a_chef_cannot_change_their_own_note_from_an_earlier_day(svc):
    old = next(e for e in run(svc.events(catalog.HISTORY_WEEKS)) if e.author == "Manju (kitchen)" and e.day < TODAY)
    assert svc.memory_rights(old, CHEF) == (False, False)
    assert svc.memory_rights(old, OWNER) == (True, True)


def test_undo_after_a_chat_save(client):
    login(client, "manju")
    r = client.post("/api/chat", json={"message": RUNOUT, "history": []}).json()
    saved = r["saved"]
    assert saved and saved[0]["event_id"]
    assert client.delete(f"/api/memories/{saved[0]['event_id']}").status_code == 200
    assert all(m["event_id"] != saved[0]["event_id"] for m in feed(client))


def test_build_event_keeps_the_given_summary_only_for_plain_notes():
    n = build_event("hi", "note", {}, day=TODAY, author="a", time="19:00", summary="Keys are with Raju.")
    assert n.summary == "Keys are with Raju."
    w = build_event("x", "waste", {"ingredient": "onion", "qty": "2"}, day=TODAY, author="a", time="19:00",
                    summary="500 kg thrown away")
    assert w.summary == "2 kg onion thrown away."


# -- deleting from Hindsight --------------------------------------------------------------------

def _fake_hindsight():
    from test_core import FakeHindsight

    class WithDocs(FakeHindsight):
        """Like Hindsight: the same document_id replaces the old one, and documents can be deleted."""
        down = False

        def __init__(self):
            super().__init__()
            self.deleted = []
            self.documents = SimpleNamespace(delete_document=self._delete_document)

        async def aretain_batch(self, bank_id, items):
            ids = {it["document_id"] for it in items}
            self.units = [u for u in self.units if u.metadata.get("event_id") not in ids]
            await super().aretain_batch(bank_id, items)

        async def _delete_document(self, bank_id, document_id):
            if self.down:
                raise ConnectionError("down")
            self.deleted.append(document_id)
            self.units = [u for u in self.units if u.metadata.get("event_id") != document_id]

    return WithDocs()


def test_edit_and_delete_reach_hindsight(history, tmp_path):
    fake = _fake_hindsight()
    mem = HindsightMemory("http://x", "k", "bank", LocalMemory(tmp_path / "m.json"), client=fake)
    run(mem.retain(history.events[:30]))
    ev = history.events[5]
    edited = build_event(ev.note, "note", {}, day=ev.day, author=ev.author, time=ev.time, event_id=ev.event_id,
                         summary="Fixed by hand.")
    run(mem.retain([edited]))
    listed = run(mem.list_events(None))
    assert len(listed) == 30 and next(e for e in listed if e.event_id == ev.event_id).summary == "Fixed by hand."

    run(mem.delete(ev.event_id))
    assert fake.deleted == [ev.event_id]
    assert len(run(mem.list_events(None))) == 29
    assert not (tmp_path / "m_deleted.json").exists() or json.loads((tmp_path / "m_deleted.json").read_text()) == []


def test_a_delete_hindsight_refuses_stays_hidden_and_is_sent_later(history, tmp_path, monkeypatch):
    monkeypatch.setattr(memmod, "RETRY_SECONDS", 0)            # try Hindsight on every call
    fake = _fake_hindsight()
    mem = HindsightMemory("http://x", "k", "bank", LocalMemory(tmp_path / "m.json"), client=fake)
    run(mem.retain(history.events[:30]))
    ev = history.events[7]
    fake.down = True                                           # lists work, but the delete fails
    run(mem.delete(ev.event_id))
    assert not fake.deleted and any(u.metadata["event_id"] == ev.event_id for u in fake.units)

    # After a restart, listing from Hindsight (which still has it), the deleted memory stays hidden.
    again = HindsightMemory("http://x", "k", "bank", LocalMemory(tmp_path / "m.json"), client=fake)
    n_lists = len([c for c in fake.calls if c[0] == "list"])
    listed = run(again.list_events(None))
    assert len([c for c in fake.calls if c[0] == "list"]) > n_lists  # it really came from Hindsight
    assert len(listed) == 29 and all(e.event_id != ev.event_id for e in listed)
    hits = run(again.recall(" ".join([ev.note, ev.summary]), None, limit=50))
    assert hits and all(h.event is None or h.event.event_id != ev.event_id for h in hits)

    fake.down = False
    run(again.list_events(None))
    assert fake.deleted == [ev.event_id]
    assert json.loads((tmp_path / "m_deleted.json").read_text()) == []
    assert again.status()["ok"]


def test_a_client_without_delete_hides_the_memory_and_keeps_using_hindsight(history, tmp_path):
    from test_core import FakeHindsight
    fake = FakeHindsight()                                     # no documents.delete_document
    mem = HindsightMemory("http://x", "k", "bank", LocalMemory(tmp_path / "m.json"), client=fake)
    run(mem.retain(history.events[:30]))
    gone = history.events[3].event_id
    run(mem.delete(gone))
    listed = run(mem.list_events(None))
    assert len(listed) == 29 and all(e.event_id != gone for e in listed)
    assert mem.status()["ok"]                                  # not treated as Hindsight being down
