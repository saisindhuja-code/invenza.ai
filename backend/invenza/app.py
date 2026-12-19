"""Invenza.ai web app. Run: uvicorn invenza.app:app --reload

Every /api route checks the login cookie and the role on the server. The page only hides
what a role can't use; the server is what refuses it.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import auth as authmod
from . import bills, catalog, ops
from .agent import Agent
from .notes import fields_for
from .config import load_settings
from .service import KitchenService

logging.basicConfig(level=logging.INFO)
# The page files live in the frontend folder next to backend/ and are served at /static.
STATIC = Path(__file__).resolve().parent.parent.parent / "frontend"
COOKIE = "invenza_session"

svc: KitchenService | None = None
agent: Agent | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global svc, agent
    svc = KitchenService(load_settings())
    await svc.startup()
    await svc.load_demo_if_empty()
    agent = Agent(svc)
    yield


app = FastAPI(title="Invenza.ai", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def no_store(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    return resp


# -- who is asking ---------------------------------------------------------------------

# Async on purpose: FastAPI runs plain 'def' dependencies on worker threads, and the one SQLite
# connection must only be used from the event loop.
async def current_user(request: Request) -> dict:
    user = svc.auth.session_user(request.cookies.get(COOKIE))
    if not user:
        raise HTTPException(401, "Please log in")
    return user


def need(perm: str):
    async def dep(user: dict = Depends(current_user)) -> dict:
        if not authmod.can(user["role"], perm):
            raise HTTPException(403, "Your role can't see this")
        return user
    return dep


def money(user: dict) -> bool:
    return authmod.can(user["role"], "money")


def week_for(user: dict, week: int | None) -> int:
    """Only the owner can replay the past; everyone else always sees today."""
    return svc.clamp_week(week if authmod.can(user["role"], "replay") else None)


def bad_request(err: Exception) -> HTTPException:
    return HTTPException(400, str(err))


# -- pages -------------------------------------------------------------------------------

@app.get("/")
async def index(request: Request):
    if not svc.auth.session_user(request.cookies.get(COOKIE)):
        return RedirectResponse("/login", status_code=303)
    return FileResponse(STATIC / "index.html")


@app.get("/login")
async def login_page():
    return FileResponse(STATIC / "login.html")


# -- login -------------------------------------------------------------------------------

class LoginIn(BaseModel):
    username: str = Field(max_length=40)
    password: str = Field(max_length=200)


@app.get("/api/login-info")
async def login_info():
    accounts = []
    if svc.settings.demo_logins:
        for a in catalog.DEMO_ACCOUNTS:
            # Offer the one-click button only while the demo password still works.
            if svc.auth.password_works(a["username"], a["password"]):  # not counted as a wrong try
                accounts.append({"username": a["username"], "password": a["password"], "name": a["name"],
                                 "role": a["role"], "role_label": authmod.ROLES[a["role"]]["label"]})
    return {"restaurant": catalog.RESTAURANT["name"], "demo_accounts": accounts}


@app.post("/api/login")
async def login(body: LoginIn, response: Response):
    if svc.auth.locked(body.username.strip().lower()):
        raise HTTPException(429, "Too many wrong tries. Wait a minute and try again.")
    user = svc.auth.check_password(body.username, body.password)
    if not user:
        raise HTTPException(401, "Wrong username or password")
    token = svc.auth.start_session(user["username"])
    response.set_cookie(COOKIE, token, max_age=authmod.SESSION_HOURS * 3600, httponly=True, samesite="lax",
                        secure=svc.settings.secure_cookies, path="/")
    return authmod.describe(user)


@app.post("/api/logout")
async def logout(request: Request, response: Response):
    svc.auth.end_session(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/me")
async def me(user: dict = Depends(current_user)):
    return authmod.describe(user)


# -- everyone ------------------------------------------------------------------------------

@app.get("/api/state")
async def state(week: int | None = None, user: dict = Depends(current_user)):
    s = await svc.state(week_for(user, week))
    s["user"] = authmod.describe(user)
    if not authmod.can(user["role"], "replay"):
        for key in ("memory", "llm", "memory_count", "suppliers"):
            s.pop(key, None)
        s["llm_on"] = svc.llm.enabled
    return s


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str

    @field_validator("content", mode="before")
    @classmethod
    def _trim(cls, v):  # a long earlier reply is cut, not refused
        return str(v)[:2000]


class ChatIn(BaseModel):
    message: str = Field(max_length=1000)
    week: int | None = None
    # Capped: it used to accept any number of items of any size and pass them to the AI.
    history: list[ChatTurn] = Field(default_factory=list)

    @field_validator("history", mode="before")
    @classmethod
    def _last_turns(cls, v):
        return list(v or [])[-20:]


@app.post("/api/chat")
async def chat(body: ChatIn, user: dict = Depends(need("chat"))):
    if not body.message.strip():
        raise HTTPException(400, "Empty message")
    history = [t.model_dump() for t in body.history]
    return await agent.reply(body.message.strip(), week_for(user, body.week), history, user=user)


class NoteIn(BaseModel):
    text: str = Field(min_length=2, max_length=500)
    # Set when the person checked the preview card (and maybe fixed it): saved exactly like this.
    kind: str | None = Field(None, max_length=20)
    data: dict[str, str | float | int | None] | None = None
    summary: str | None = Field(None, max_length=300)

    @field_validator("data")
    @classmethod
    def _small(cls, v):
        if v and (len(v) > 20 or any(len(k) > 40 or len(str(x)) > 40 for k, x in v.items())):
            raise ValueError("too many or too long details")
        return v


class TextIn(BaseModel):
    text: str = Field(min_length=2, max_length=500)


class MemoryEditIn(BaseModel):
    kind: str = Field(max_length=20)
    data: dict[str, str | float | int | None] = Field(default_factory=dict)

    @field_validator("data")
    @classmethod
    def _small(cls, v):
        if len(v) > 20 or any(len(k) > 40 or len(str(x)) > 40 for k, x in v.items()):
            raise ValueError("too many or too long details")
        return v


@app.get("/api/notes/fields")
async def note_fields(user: dict = Depends(need("notes"))):
    return fields_for(user["role"])


@app.post("/api/notes/preview")
async def note_preview(body: TextIn, user: dict = Depends(need("notes"))):
    """What a message would be saved as, for the person to check before saving. Nothing is saved."""
    ev = await svc.preview_note(body.text, ops.author_of(user), user["role"])
    return {"draft": {**svc.memory_item(ev, user), "can_edit": True, "can_delete": False},
            "suggestion": ev.summary.startswith("Suggested rule")}


@app.post("/api/remember")
async def remember(body: NoteIn, user: dict = Depends(need("notes"))):
    author = ops.author_of(user)  # the author is whoever is logged in
    try:
        if body.kind:
            ev = await svc.save_checked(body.text, body.kind, body.data or {}, author, user["role"], body.summary)
        else:
            ev = await svc.remember(body.text, author, user["role"])
    except ValueError as err:
        raise bad_request(err) from err
    return {"saved": ev.to_dict(), "item": svc.memory_item(ev, user)}


@app.get("/api/memories/{event_id}")
async def memory_one(event_id: str, user: dict = Depends(need("notes"))):
    ev = await svc.find_memory(event_id)
    if not ev or (user["role"] != "owner" and ev.kind not in _kinds_for(user) and ev.author != ops.author_of(user)):
        raise HTTPException(404, "No such memory")
    return svc.memory_item(ev, user)


@app.put("/api/memories/{event_id}")
async def memory_edit(event_id: str, body: MemoryEditIn, user: dict = Depends(need("notes"))):
    try:
        ev = await svc.edit_memory(event_id, body.kind, body.data, user)
    except LookupError as err:
        raise HTTPException(404, "No such memory") from err
    except PermissionError as err:
        raise HTTPException(403, str(err)) from err
    except ValueError as err:
        raise bad_request(err) from err
    return {"saved": ev.to_dict(), "item": svc.memory_item(ev, user)}


@app.delete("/api/memories/{event_id}")
async def memory_delete(event_id: str, user: dict = Depends(need("notes"))):
    try:
        await svc.delete_memory(event_id, user)
    except LookupError as err:
        raise HTTPException(404, "No such memory") from err
    except PermissionError as err:
        raise HTTPException(403, str(err)) from err
    return {"ok": True}


# -- owner: planning, memory, money ----------------------------------------------------------

@app.get("/api/plan")
async def plan(week: int | None = None, weekday: str | None = None, target: str | None = None,
               memory: bool = True, user: dict = Depends(need("plan"))):
    wd = catalog.WEEKDAYS.index(weekday) if weekday in catalog.WEEKDAYS else None
    try:
        t = date.fromisoformat(target) if target else None
    except ValueError as err:  # "?target=tomorrow" used to be a 500 error
        raise HTTPException(400, "target must be a date like 2026-05-22") from err
    return await svc.plan(week_for(user, week), wd, t, use_memory=memory)


@app.get("/api/savings")
async def savings(week: int | None = None, user: dict = Depends(need("money"))):
    """Estimate purchase spend the memory-informed plan may avoid vs a sales-only forecast.

    This is a planning estimate, not audited cash savings: it compares two forecasts
    for the same upcoming order and prices only quantities the recommendation reduces.
    """
    selected_week = week_for(user, week)
    plan = await svc.plan(selected_week)
    lines = []
    total = 0.0
    for line in plan["lines"]:
        reduced_qty = max(0.0, float(line["sales_only"]) - float(line["recommended"]))
        unit_price = float(line["supplier"].get("price") or 0)
        amount = round(reduced_qty * unit_price)
        if reduced_qty > 0 and amount > 0:
            lines.append({
                "name": line["name"],
                "unit": line["unit"],
                "reduced_qty": round(reduced_qty, 2),
                "sales_only": line["sales_only"],
                "recommended": line["recommended"],
                "unit_price": unit_price,
                "estimated_amount": amount,
            })
            total += amount
    return {
        "target": plan["target"],
        "target_label": plan["target_label"],
        "as_of": plan["as_of"],
        "memory_used": plan["memory_used"],
        "estimated_amount": round(total),
        "lines": lines,
        "basis": "Difference between the sales-only order forecast and Invenza.ai's memory-informed recommendation, multiplied by the selected supplier's latest unit price.",
        "disclaimer": "This is potential purchase spend avoided on the upcoming order, not confirmed cash savings. Actual savings depend on what is ordered, used and carried over."
    }


@app.get("/api/brief")
async def brief(week: int | None = None, lang: str = "en", user: dict = Depends(need("brief"))):
    return await svc.brief(week_for(user, week), lang)


@app.get("/api/lessons")
async def lessons(week: int | None = None, reflect: bool = False, user: dict = Depends(need("memory"))):
    return await svc.lessons(week_for(user, week), reflect)


KITCHEN_KINDS = {"stockout", "waste", "event_demand", "quality", "note"}
STORES_KINDS = {"late_delivery", "short_weight", "quality", "price_change", "rule", "purchase"}


def _kinds_for(user: dict) -> set[str]:
    return KITCHEN_KINDS if user["role"] == "chef" else STORES_KINDS


@app.get("/api/memories")
async def memories(week: int | None = None, limit: int = 12, user: dict = Depends(need("notes"))):
    limit = max(1, min(limit, 60))
    if user["role"] == "owner":
        evs = await svc.events(week_for(user, week))
    else:
        # Their role's kinds of note, plus anything they wrote themselves (so they can fix it).
        me = ops.author_of(user)
        evs = [e for e in await svc.events(catalog.HISTORY_WEEKS) if e.kind in _kinds_for(user) or e.author == me]
    return {"memories": [svc.memory_item(e, user) for e in evs[-limit:]]}


@app.get("/api/suppliers")
async def suppliers(week: int | None = None, user: dict = Depends(need("suppliers"))):
    return await svc.scorecard(week_for(user, week))


@app.get("/api/supplier/{code}")
async def supplier(code: str, week: int | None = None, user: dict = Depends(need("deliveries"))):
    if code not in catalog.SUPPLIERS:
        raise HTTPException(404, "Unknown supplier")
    return await svc.supplier(code, week_for(user, week))


@app.get("/api/ideas")
async def ideas(week: int | None = None, user: dict = Depends(need("ideas"))):
    return await svc.ideas(week_for(user, week))


@app.post("/api/pos-upload")
async def pos_upload(file: UploadFile = File(...), user: dict = Depends(need("demo"))):
    raw = await file.read(2_000_001)
    if len(raw) > 2_000_000:
        raise HTTPException(413, "File too big")
    try:
        n = await svc.import_pos(raw.decode("utf-8-sig"))
    except (KeyError, ValueError, UnicodeDecodeError) as err:
        raise HTTPException(400, f"Could not read the CSV: {err}") from err
    return {"rows": n}


@app.post("/api/reset-demo")
async def reset_demo(user: dict = Depends(need("demo"))):
    return await svc.seed(reset=True)


# -- owner + kitchen: sales, rush hours, stock, prep -----------------------------------------------

@app.get("/api/rush")
async def rush(week: int | None = None, user: dict = Depends(need("rush"))):
    return await svc.rush(week_for(user, week))


@app.get("/api/popular")
async def popular(week: int | None = None, user: dict = Depends(need("sales"))):
    return await svc.popular(week_for(user, week), money(user))


@app.get("/api/usage")
async def usage(week: int | None = None, user: dict = Depends(need("usage"))):
    return await svc.usage(week_for(user, week))


@app.get("/api/stock")
async def stock(user: dict = Depends(need("stock.low"))):
    s = await svc.stock()
    if not authmod.can(user["role"], "stock"):  # stores staff: only what needs buying or checking
        keep = ("ingredient", "name", "unit", "left", "pending", "status", "runout", "days_cover")
        s["rows"] = [{k: r[k] for k in keep} for r in s["rows"]
                     if r["status"] != "ok" or (r["days_cover"] is not None and r["days_cover"] < 3)]
    return s


@app.get("/api/prep")
async def prep(user: dict = Depends(need("prep"))):
    return await svc.prep()


# -- stores: deliveries and the buy list -----------------------------------------------------------

@app.get("/api/deliveries")
async def deliveries(user: dict = Depends(need("deliveries"))):
    return await svc.deliveries(authmod.can(user["role"], "prices"))


class ReceiveIn(BaseModel):
    billed_qty: float
    received_qty: float
    arrived: str = Field(pattern=r"^\d{2}:\d{2}$")
    quality: str = "good"
    note: str = Field("", max_length=300)


@app.post("/api/deliveries/{po_id}/receive")
async def receive(po_id: int, body: ReceiveIn, user: dict = Depends(need("deliveries"))):
    try:
        return await svc.receive(po_id, body.billed_qty, body.received_qty, body.arrived, body.quality,
                                 body.note, user)
    except ValueError as err:
        raise bad_request(err) from err


@app.get("/api/buy-list")
async def buy_list(user: dict = Depends(need("buy"))):
    return await svc.buy_list()


# -- stores + owner: bill scanning ---------------------------------------------------------------------
# read  -> the AI reads a photo or pasted text; code decides the store and the cost. Nothing is saved.
# check -> the same checks again after the person has edited the reading.
# save  -> logs the bill and teaches memory the purchase and any price rise.
# scan  -> read + save in one step (no review), kept for API clients.

@app.get("/api/bills")
async def bills_log(user: dict = Depends(need("bills"))):
    return await svc.bill_log()


async def _bill_upload(file: UploadFile | None) -> tuple[bytes | None, str]:
    if file is None:
        return None, ""
    raw = await file.read(bills.MAX_IMAGE_BYTES + 1)
    if len(raw) > bills.MAX_IMAGE_BYTES:
        raise HTTPException(413, "Photo too big (2 MB max)")
    content_type = file.content_type or ""
    if content_type not in bills.IMAGE_TYPES:
        raise HTTPException(400, "Please upload a bill photo (JPG, PNG, WEBP or GIF), or paste the bill text")
    return raw, content_type


@app.post("/api/bills/read")
async def bills_read(file: UploadFile | None = File(None), text: str = Form("", max_length=4000),
                     user: dict = Depends(need("bills"))):
    raw, content_type = await _bill_upload(file)
    try:
        return await svc.read_bill(raw, content_type, text, user)
    except ValueError as err:
        raise bad_request(err) from err


class BillLineIn(BaseModel):
    name: str = Field("", max_length=80)
    ingredient: str | None = Field(None, max_length=20)
    qty: float | None = None
    unit: str | None = Field(None, max_length=10)
    unit_price: float | None = None
    amount: float | None = None
    category: str | None = Field(None, max_length=20)
    expiry: str | None = Field(None, max_length=10)


class BillIn(BaseModel):
    store: str = Field("", max_length=80)
    bill_no: str | None = Field(None, max_length=40)
    bill_date: str | None = Field(None, max_length=10)
    payment: str | None = Field(None, max_length=10)
    subtotal: float | None = None
    tax: float | None = None
    discount: float | None = None
    total: float | None = None
    how: str = Field("rules", max_length=10)
    lines: list[BillLineIn] = Field(max_length=bills.MAX_LINES)
    allow_duplicate: bool = False  # the person was told it looks already saved, and said save anyway


@app.post("/api/bills/check")
async def bills_check(body: BillIn, user: dict = Depends(need("bills"))):
    try:
        return svc.check_bill(body.model_dump(), user)
    except ValueError as err:
        raise bad_request(err) from err


@app.post("/api/bills/save")
async def bills_save(body: BillIn, user: dict = Depends(need("bills"))):
    try:
        return await svc.save_bill(body.model_dump(), user)
    except bills.DuplicateBill as err:
        raise HTTPException(409, str(err)) from err
    except ValueError as err:
        raise bad_request(err) from err


@app.post("/api/bills/scan")
async def bills_scan(file: UploadFile | None = File(None), text: str = Form("", max_length=4000),
                     user: dict = Depends(need("bills"))):
    raw, content_type = await _bill_upload(file)
    try:
        return await svc.scan_bill(raw, content_type, text, user)
    except ValueError as err:
        raise bad_request(err) from err


@app.post("/api/buy-list/place")
async def place(user: dict = Depends(need("buy"))):
    try:
        return await svc.place_orders()
    except ValueError as err:
        raise bad_request(err) from err


# -- front of house: bookings and orders -------------------------------------------------------------

@app.get("/api/reservations")
async def reservations(days: int = 7, user: dict = Depends(need("reservations.view"))):
    days = max(1, min(days, 31))
    return ops.reservations_view(svc.db, catalog.DEMO_TODAY, days, authmod.can(user["role"], "reservations.edit"))


class ReservationIn(BaseModel):
    day: str
    time: str = Field(pattern=r"^\d{2}:\d{2}$")
    name: str = Field(max_length=60)
    phone: str = Field("", max_length=20)
    party: int
    table_no: str = Field("", max_length=20)
    notes: str = Field("", max_length=200)


@app.post("/api/reservations")
async def add_reservation(body: ReservationIn, user: dict = Depends(need("reservations.edit"))):
    try:
        r = ops.check_reservation(body.model_dump(), catalog.DEMO_TODAY)
    except ValueError as err:
        raise bad_request(err) from err
    rid = svc.db.add_reservation({**r, "created_by": ops.author_of(user)})
    return {"id": rid}


class StatusIn(BaseModel):
    status: str


@app.post("/api/reservations/{rid}/status")
async def reservation_status(rid: int, body: StatusIn, user: dict = Depends(need("reservations.edit"))):
    if body.status not in ops.RES_STATUSES:
        raise HTTPException(400, "Unknown status")
    if not svc.db.set_reservation_status(rid, body.status):
        raise HTTPException(404, "No such booking")
    return {"ok": True}


@app.get("/api/orders")
async def orders(user: dict = Depends(need("orders.kitchen"))):
    return ops.orders_view(svc.db, catalog.DEMO_TODAY, money(user))


class OrderIn(BaseModel):
    channel: str = "dine-in"
    table_no: str = Field("", max_length=10)
    items: dict[str, int]
    note: str = Field("", max_length=200)


@app.post("/api/orders")
async def take_order(body: OrderIn, user: dict = Depends(need("orders.take"))):
    try:
        return svc.take_order(body.model_dump(), user)
    except ValueError as err:
        raise bad_request(err) from err


@app.post("/api/orders/{oid}/status")
async def order_status(oid: int, body: StatusIn, user: dict = Depends(need("orders.kitchen"))):
    try:
        return svc.set_order_status(oid, body.status, user["role"])
    except LookupError as err:
        raise HTTPException(404, str(err)) from err
    except PermissionError as err:
        raise HTTPException(403, str(err)) from err
    except ValueError as err:
        raise bad_request(err) from err


# -- owner: the team ------------------------------------------------------------------------------------

@app.get("/api/team")
async def team(user: dict = Depends(need("team"))):
    return {"users": svc.auth.users(), "roles": {k: v["label"] for k, v in authmod.ROLES.items()}}


class NewUserIn(BaseModel):
    username: str = Field(max_length=30)
    name: str = Field(max_length=40)
    role: str
    password: str = Field(max_length=200)


@app.post("/api/team")
async def add_user(body: NewUserIn, user: dict = Depends(need("team"))):
    try:
        svc.auth.create_user(body.username, body.name, body.role, body.password)
    except ValueError as err:
        raise bad_request(err) from err
    return {"ok": True}


class PasswordIn(BaseModel):
    password: str = Field(max_length=200)


@app.post("/api/team/{username}/password")
async def set_password(username: str, body: PasswordIn, user: dict = Depends(need("team"))):
    try:
        svc.auth.set_password(username, body.password)
    except LookupError as err:
        raise HTTPException(404, "No such user") from err
    except ValueError as err:
        raise bad_request(err) from err
    return {"ok": True}


class ActiveIn(BaseModel):
    active: bool


@app.post("/api/team/{username}/active")
async def set_active(username: str, body: ActiveIn, user: dict = Depends(need("team"))):
    if username.strip().lower() == user["username"]:  # "RAVI" used to get past this check
        raise HTTPException(400, "You can't switch off your own login")
    try:
        svc.auth.set_active(username, body.active)
    except LookupError as err:
        raise HTTPException(404, "No such user") from err
    return {"ok": True}


class MyPasswordIn(BaseModel):
    current: str = Field(max_length=200)
    password: str = Field(max_length=200)


@app.post("/api/me/password")
async def my_password(body: MyPasswordIn, user: dict = Depends(current_user)):
    # Ask for the current password, so someone using a login left open on the kitchen tablet
    # can't lock the owner out. Wrong answers count towards the 5-tries lockout.
    if svc.auth.locked(user["username"]):
        raise HTTPException(429, "Too many wrong tries. Wait a minute and try again.")
    if not svc.auth.check_password(user["username"], body.current):
        raise HTTPException(403, "Your current password is not right")
    try:
        svc.auth.set_password(user["username"], body.password)
    except ValueError as err:
        raise bad_request(err) from err
    return {"ok": True}
