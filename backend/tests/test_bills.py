"""Bill scanning: the AI reads, code decides the store and the cost, memory learns price rises.
Owner and stores only."""

import json
from types import SimpleNamespace

import pytest
from conftest import make_settings, run
from fastapi.testclient import TestClient

from invenza import app as webapp
from invenza import bills, catalog
from invenza.bills import match_supplier, parse_bill_text, settle

PW = {a["username"]: a["password"] for a in catalog.DEMO_ACCOUNTS}

BILL = """Sai Krishna Dairy
Bill date: 18/05/2026
Paneer 2 kg @ 400
Curd 3 kg @ 60
Cream 1 L @ 220
"""

# A regular supplier that charges more than usual for paneer (400 -> 430), with GST lines.
DAIRY_RISE = """SAI KRISHNA DAIRY, Jayanagar
Bill No: SK-2291   Date: 18/05/2026
Paneer 2 kg @ 430 860
Curd 5 kg @ 60 300
Cream 1 L @ 220 220
Sub total 1380
CGST 2.5% 34.50
SGST 2.5% 34.50
Grand Total 1449
Paid by UPI
"""

# A shop that is not a regular supplier, with lines the kitchen doesn't track.
LOCAL_SHOP = """Shree Ganesh Provision Stores
Invoice No: 4471
Date: 18-05-2026
Garam masala 500 g 260
Sunflower oil 5 L 790
Onion 10 kg @ 34 340
Parcel boxes 2 pack 180
Total 1570
"""


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "load_settings", lambda: make_settings(tmp_path))
    with TestClient(webapp.app) as c:
        yield c


def login(c: TestClient, user: str) -> TestClient:
    r = c.post("/api/login", json={"username": user, "password": PW[user]})
    assert r.status_code == 200, r.text
    return c


# -- who can see it ---------------------------------------------------------------------------

def test_chef_cannot_see_bills(client):
    login(client, "manju")
    assert client.get("/api/bills").status_code == 403
    assert client.post("/api/bills/scan", data={"text": BILL}).status_code == 403
    assert client.post("/api/bills/read", data={"text": BILL}).status_code == 403
    assert client.post("/api/bills/save", json={"store": "X", "lines": [{"name": "Paneer", "amount": 1}]}).status_code == 403


def test_owner_and_worker_can(client):
    login(client, "ravi")
    assert client.get("/api/bills").status_code == 200
    assert client.post("/api/bills/scan", data={"text": BILL}).status_code == 200
    client.post("/api/logout")
    login(client, "suresh")
    assert client.get("/api/bills").status_code == 200
    assert client.post("/api/bills/scan", data={"text": BILL}).status_code == 200


# -- one-step scan (no review) ----------------------------------------------------------------

def test_text_scan_logs_date_time_price_and_expiry(client):
    login(client, "suresh")
    r = client.post("/api/bills/scan", data={"text": BILL})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["how"] == "rules"  # no AI key in tests: the offline parser reads it
    assert out["supplier"] == "Sai Krishna Dairy"
    assert {row["ingredient"] for row in out["rows"]} == {"paneer", "curd", "cream"}
    log = client.get("/api/bills").json()
    assert len(log["rows"]) == 3
    paneer = next(row for row in log["rows"] if row["ingredient"] == "paneer")
    assert paneer["day"] == catalog.DEMO_TODAY.isoformat()  # the scan date
    assert paneer["time"]  # the scan time
    assert paneer["unit_price"] == 400 and paneer["amount"] == 800
    assert paneer["expiry"] == "2026-05-21"  # bill date + paneer's 3-day keep
    assert paneer["expiry_source"] == "shelf life"
    assert paneer["status"] == "fresh"
    assert "Suresh" in paneer["created_by"]
    assert paneer["bill_id"] == log["bills"][0]["id"]


def test_bill_printed_expiry_is_used(client):
    login(client, "ravi")
    text = "Fresh Farm Traders\nButter 1 kg @ 520 exp 20/05/2026\n"
    r = client.post("/api/bills/scan", data={"text": text})
    assert r.status_code == 200, r.text
    row = next(row for row in client.get("/api/bills").json()["rows"] if row["ingredient"] == "butter")
    assert row["expiry"] == "2026-05-20"
    assert row["expiry_source"] == "bill"
    assert row["status"] == "expiring"  # 2 days out


def test_scan_needs_a_photo_or_text(client):
    login(client, "suresh")
    assert client.post("/api/bills/scan", data={}).status_code == 400
    assert client.post("/api/bills/read", data={}).status_code == 400


def test_photo_without_ai_key_says_so(client):
    login(client, "suresh")
    r = client.post("/api/bills/read", files={"file": ("bill.png", b"\x89PNG fake", "image/png")})
    assert r.status_code == 400
    assert "GROQ_API_KEY" in r.json()["detail"]


def test_not_an_image_is_refused(client):
    login(client, "suresh")
    r = client.post("/api/bills/read", files={"file": ("bill.pdf", b"%PDF-1.4", "application/pdf")})
    assert r.status_code == 400


# -- read -> check -> save --------------------------------------------------------------------

def test_read_decides_store_and_cost_but_saves_nothing(client):
    login(client, "suresh")
    r = client.post("/api/bills/read", data={"text": DAIRY_RISE})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["store"] == "Sai Krishna Dairy" and b["supplier_code"] == "C" and b["store_kind"] == "regular"
    assert b["bill_no"] == "SK-2291" and b["bill_date"] == "2026-05-18" and b["payment"] == "upi"
    assert b["lines_total"] == 1380 and b["tax"] == 69 and b["total"] == 1449 and b["total_source"] == "bill"
    assert b["check"]["ok"], b["check"]
    rise = [p for p in b["prices"] if p["rise"]]
    assert [(p["ingredient"], p["usual"], p["rate"]) for p in rise] == [("paneer", 400, 430)]
    log = client.get("/api/bills").json()
    assert log["bills"] == [] and log["rows"] == []  # reading never saves


def _dairy_price_rises(client) -> int:
    card = client.get("/api/suppliers").json()
    return next(s for s in card["suppliers"] if s["code"] == "C")["price_changes"]


def test_save_logs_the_bill_and_teaches_memory_the_price_rise(client):
    login(client, "ravi")
    before = _dairy_price_rises(client)
    client.post("/api/logout")
    login(client, "suresh")
    draft = client.post("/api/bills/read", data={"text": DAIRY_RISE}).json()
    r = client.post("/api/bills/save", json=draft)
    assert r.status_code == 200, r.text
    saved = r.json()
    kinds = sorted(e["kind"] for e in saved["remembered"])
    assert kinds == ["price_change", "purchase"]
    rise = next(e for e in saved["remembered"] if e["kind"] == "price_change")
    assert rise["supplier"] == "C" and rise["ingredient"] == "paneer"
    assert rise["old_price"] == "400" and rise["new_price"] == "430"
    assert "Suresh" in rise["author"]
    log = client.get("/api/bills").json()
    assert len(log["bills"]) == 1 and log["bills"][0]["total"] == 1449
    assert log["spend"]["total"] == 1449
    assert log["spend"]["by_store"][0]["store"] == "Sai Krishna Dairy"
    # The owner's supplier scorecard now counts the price rise the stores login scanned.
    client.post("/api/logout")
    login(client, "ravi")
    assert _dairy_price_rises(client) == before + 1


def test_new_store_is_kept_and_compared_with_regular_suppliers(client):
    login(client, "ravi")
    b = client.post("/api/bills/read", data={"text": LOCAL_SHOP}).json()
    assert b["store"] == "Shree Ganesh Provision Stores" and b["store_kind"] == "new" and b["supplier_code"] is None
    assert b["bill_no"] == "4471"
    names = [l["name"] for l in b["lines"]]
    assert names == ["Garam masala", "Sunflower oil", "Onion", "Parcel boxes"]
    masala = b["lines"][0]
    assert masala["ingredient"] is None and masala["qty"] == 0.5 and masala["unit"] == "kg"
    assert masala["unit_price"] == 520 and masala["category"] == "grocery"
    assert b["lines"][3]["category"] == "packaging"
    assert b["total"] == 1570 and b["check"]["ok"]
    onion = next(p for p in b["prices"] if p["ingredient"] == "onion")
    assert onion["rise"] is False and "less than Fresh Farm" in onion["text"]
    saved = client.post("/api/bills/save", json=b).json()
    assert [e["kind"] for e in saved["remembered"]] == ["purchase"]  # a new shop's rate is not a "rise"
    assert [r["ingredient"] for r in saved["rows"]] == ["onion"]  # only tracked items get an expiry


def test_edits_are_checked_again_on_the_server(client):
    login(client, "suresh")
    b = client.post("/api/bills/read", data={"text": LOCAL_SHOP}).json()
    b["lines"] = b["lines"][:3]  # someone removes the boxes line
    r = client.post("/api/bills/check", json=b)
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["lines_total"] == 1390 and c["total"] == 1570
    assert not c["check"]["ok"] and "180" in c["check"]["text"]
    b["store"] = ""
    assert client.post("/api/bills/save", json=b).status_code == 400  # a bill needs a store
    b["store"], b["lines"] = "X", []
    assert client.post("/api/bills/save", json=b).status_code == 400  # and at least one line


def test_no_printed_total_is_added_up(client):
    login(client, "suresh")
    b = client.post("/api/bills/read", data={"text": BILL}).json()
    assert b["total_printed"] is None and b["total_source"] == "added up"
    assert b["total"] == 800 + 180 + 220


def test_second_scan_of_the_same_bill_is_flagged(client):
    login(client, "suresh")
    first = client.post("/api/bills/read", data={"text": DAIRY_RISE}).json()
    assert first["duplicate"] is None
    client.post("/api/bills/save", json=first)
    again = client.post("/api/bills/read", data={"text": DAIRY_RISE}).json()
    assert again["duplicate"] and again["duplicate"]["total"] == 1449


# -- the offline parser ------------------------------------------------------------------------

def test_parse_bill_text():
    out = parse_bill_text(BILL)
    assert out["store"] == "Sai Krishna Dairy"
    assert out["bill_date"] == catalog.DEMO_TODAY
    paneer = next(i for i in out["lines"] if i["ingredient"] == "paneer")
    assert paneer["qty"] == 2 and paneer["unit_price"] == 400 and paneer["amount"] == 800
    cream = next(i for i in out["lines"] if i["ingredient"] == "cream")
    assert cream["qty"] == 1 and cream["unit"] == "L"


def test_parse_bill_text_uses_aliases():
    out = parse_bill_text("Dahi 5 kg @ 60\nPyaz 10 kg @ 30\nChawal 50 kg @ 95")
    assert {i["ingredient"] for i in out["lines"]} == {"curd", "onion", "rice"}


def test_store_matching_needs_the_suppliers_own_name():
    assert match_supplier("SRI LAKSHMI POULTRY FARM") == "A"
    assert match_supplier("Royal Chicken") == "B"
    assert match_supplier("SaiKrishna Dairy") == "C"
    assert match_supplier("Lakshmi Provision Stores") is None  # a different shop
    assert match_supplier("Nandini Dairy Parlour") is None
    assert match_supplier(None) is None


# -- reading with the AI (a fake model, never the real one) --------------------------------------------

class FakeLLM:
    enabled = True
    model = vision_model = "fake/vision"

    def __init__(self, reply: dict):
        self.reply = reply
        self.calls = []

    async def complete(self, messages, **kw):
        self.calls.append((messages, kw))
        return SimpleNamespace(content=json.dumps(self.reply))


AI_READING = {
    "store": "Metro Fresh Mart", "bill_no": "MF/88", "bill_date": "2026-05-18",
    "items": [
        {"name": "Paneer block", "ingredient": "paneer", "qty": 1, "unit": "kg", "unit_price": 380, "amount": 380,
         "category": "dairy"},
        {"name": "Kashmiri chilli powder", "ingredient": None, "qty": 200, "unit": "g", "unit_price": None,
         "amount": 90, "category": "grocery"},
        {"name": "Ghee", "ingredient": None, "qty": 1, "unit": "L", "unit_price": 640, "amount": 640, "category": "dairy"},
    ],
    "subtotal": 1110, "tax_lines": [27.75, 27.75], "discount": None, "total": 1165.5, "payment": "cash",
}


def test_photo_is_read_by_the_vision_model_and_checked_by_code(svc):
    llm = FakeLLM(AI_READING)
    draft = run(bills.read_bill(b"\x89PNG...", "image/png", "", llm))
    _, kw = llm.calls[0]
    assert kw["model"] == "fake/vision" and kw["json_mode"] is True
    assert draft["how"] == "AI" and draft["store"] == "Metro Fresh Mart"
    b = settle(draft, svc.db, catalog.DEMO_TODAY)
    assert b["store_kind"] == "new" and b["payment"] == "cash"
    assert b["lines_total"] == 1110 and b["tax"] == 55.5 and b["total"] == 1165.5
    assert b["check"]["ok"], b["check"]
    chilli = b["lines"][1]
    assert chilli["qty"] == 0.2 and chilli["unit"] == "kg" and chilli["unit_price"] == 450


def test_ai_numbers_not_on_pasted_text_are_dropped(svc):
    text = "Metro Fresh Mart\nPaneer block 1 kg 380\nTotal 380\n"
    made_up = {**AI_READING, "items": [{"name": "Paneer block", "ingredient": "paneer", "qty": 1, "unit": "kg",
                                        "unit_price": 380, "amount": 999}], "tax_lines": [], "total": 380}
    draft = run(bills.read_bill(None, "", text, FakeLLM(made_up)))
    paneer = draft["lines"][0]
    assert paneer["amount"] == 380  # 999 is not on the bill, so code works it out from qty x rate
    assert draft["subtotal"] is None  # 1110 is not on the bill either


def test_ai_failure_falls_back_to_the_parser(svc):
    class Broken(FakeLLM):
        async def complete(self, messages, **kw):
            raise RuntimeError("rate limited")
    draft = run(bills.read_bill(None, "", BILL, Broken({})))
    assert draft["how"] == "rules" and len(draft["lines"]) == 3


def test_recheck_keeps_estimated_expiry_an_estimate(client):
    login(client, "suresh")
    b = client.post("/api/bills/read", data={"text": BILL}).json()
    paneer = next(l for l in b["lines"] if l["ingredient"] == "paneer")
    assert paneer["expiry"] is None and paneer["use_by"] == "2026-05-21" and paneer["expiry_source"] == "shelf life"
    again = client.post("/api/bills/check", json=b).json()
    paneer = next(l for l in again["lines"] if l["ingredient"] == "paneer")
    assert paneer["expiry_source"] == "shelf life"


def test_chat_answers_spend_questions_from_saved_bills(client):
    login(client, "suresh")
    client.post("/api/bills/save", json=client.post("/api/bills/read", data={"text": DAIRY_RISE}).json())
    r = client.post("/api/chat", json={"message": "How much have we spent on bills?"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["tools"] == ["recent_bills"] and "1,449" in out["reply"] and "Sai Krishna Dairy" in out["reply"]
