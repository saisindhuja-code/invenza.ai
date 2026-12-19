"""One place that ties the database, the memory and the LLM together for the web app and the agent."""

from __future__ import annotations

import dataclasses
import logging
import re
from datetime import date, datetime, timedelta

from . import analytics, bills, catalog, ops, suggest
from .auth import Auth, secret_for
from .brief import template_en, weekly_facts, write_brief
from .config import Settings
from .db import KitchenDB
from .generator import generate
from .insights import Index, evidence, lessons, supplier_report
from .llm import LLM
from .memory import HindsightMemory, LocalMemory, MemoryEvent, build_memory
from .notes import KIND_LABELS, NOTE_FIELDS, build_event, extract_note
from .planner import next_weekday, plan_order

log = logging.getLogger(__name__)

# Memories made by the app itself (from a saved bill, or the POS summary). They can't be edited by
# hand; the owner may delete one.
SYSTEM_KINDS = {"purchase", "sales_digest"}


class KitchenService:
    def __init__(self, settings: Settings, memory=None, llm: LLM | None = None):
        self.settings = settings
        self.db = KitchenDB(settings.data_dir / "kitchen.db")
        self.memory = memory or build_memory(settings)
        self.llm = llm or LLM(settings)
        self._brief_cache: dict[tuple[str, str], dict] = {}
        self.auth = Auth(self.db, secret_for(settings))

    async def startup(self) -> None:
        await self.memory.setup()
        self.auth.ensure_demo_users(catalog.DEMO_ACCOUNTS)

    def now(self) -> tuple[int, int]:
        """Time of day in the demo restaurant: pinned (INVENZA_CLOCK=19:00) or the real clock."""
        clock = (self.settings.clock or "").strip().lower()
        if clock != "live":
            m = re.fullmatch(r"(\d{1,2}):(\d{2})", clock)
            if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
                return int(m.group(1)), int(m.group(2))
            # "7pm" or "19.00" used to crash every page that shows the time.
            if clock != self._bad_clock:
                self._bad_clock = clock
                log.warning("INVENZA_CLOCK=%r is not HH:MM or 'live'; using 19:00", self.settings.clock)
            return 19, 0
        t = datetime.now()
        return t.hour, t.minute

    _bad_clock: str | None = None

    @property
    def clock_live(self) -> bool:
        return (self.settings.clock or "").strip().lower() == "live"

    def now_label(self) -> str:
        h, m = self.now()
        return f"{h:02d}:{m:02d}"

    # -- the replay slider -------------------------------------------------

    @staticmethod
    def clamp_week(week: int | None) -> int:
        if week is None:
            return catalog.HISTORY_WEEKS
        return max(0, min(catalog.HISTORY_WEEKS, int(week)))

    def as_of(self, week: int) -> date:
        return catalog.as_of_for_week(self.clamp_week(week))

    def _memory_as_of(self, week: int) -> date | None:
        """None means 'everything, including today's notes'."""
        week = self.clamp_week(week)
        return None if week >= catalog.HISTORY_WEEKS else self.as_of(week)

    async def events(self, week: int) -> list[MemoryEvent]:
        return await self.memory.list_events(self._memory_as_of(week))

    async def state(self, week: int) -> dict:
        week = self.clamp_week(week)
        evs = await self.events(week)
        return {
            "restaurant": catalog.RESTAURANT,
            "today": catalog.DEMO_TODAY.isoformat(),
            # The demo day, which every number on screen is about (this used to be the computer's date).
            "today_label": f"{catalog.fmt_day(catalog.DEMO_TODAY)} {catalog.DEMO_TODAY.year}",
            "clock_live": self.clock_live,
            "week": week,
            "max_week": catalog.HISTORY_WEEKS,
            "as_of": self.as_of(week).isoformat(),
            "as_of_label": catalog.fmt_day(self.as_of(week)),
            "memory": self.memory.status(),
            "memory_count": len(evs),
            "llm": self.llm.status(),
            "has_data": self.db.last_sales_day() is not None,
            "suppliers": {k: v["name"] for k, v in catalog.SUPPLIERS.items()},
            "clock": self.now_label(),
        }

    # -- features ----------------------------------------------------------

    def target_for(self, week: int, weekday: int | None = None, target: date | None = None) -> date:
        if target:
            return target
        return next_weekday(self.as_of(week), 4 if weekday is None else weekday)

    async def plan(self, week: int, weekday: int | None = None, target: date | None = None,
                   use_memory: bool = True) -> dict:
        week = self.clamp_week(week)
        evs = await self.events(week) if use_memory else []
        return plan_order(self.db, evs, self.target_for(week, weekday, target), self.as_of(week), use_memory)

    def _week_end(self, week: int) -> date:
        as_of = self.as_of(week)
        return as_of if as_of.weekday() == 6 else as_of - timedelta(days=as_of.weekday() + 1)

    async def brief(self, week: int, lang: str = "en") -> dict:
        week = self.clamp_week(week)
        facts = weekly_facts(self.db, await self.events(week), self._week_end(week), self.as_of(week))
        if not facts:
            return {"facts": None, "text": "No full week of sales yet. Move the slider forward.", "written_by": "template", "note": None}
        key = (lang, template_en(facts))  # same facts, same language: reuse the AI's wording
        out = self._brief_cache.get(key)
        if out is None:
            out = await write_brief(facts, lang, self.llm)
            if out["written_by"] == "llm":
                self._brief_cache[key] = out
        return {"facts": facts, **out}

    async def lessons(self, week: int, reflect: bool = False) -> dict:
        week = self.clamp_week(week)
        evs = await self.events(week)
        items = [l.to_dict() for l in lessons(self.db, Index.build(evs), self.as_of(week))]
        reflection = None
        if reflect and evs:
            reflection = await self.memory.reflect(
                "What are the biggest recurring problems in this kitchen, and what should Ravi do about each? "
                "Give at most 4 short points with dates as evidence.", self._memory_as_of(week))
        return {"lessons": items, "reflection": reflection, "memory_count": len(evs)}

    async def recent_memories(self, week: int, limit: int = 12) -> list[dict]:
        evs = await self.events(week)
        return evidence(evs[-limit:]) if evs else []

    @staticmethod
    def _as_suggestion(ev: MemoryEvent) -> MemoryEvent:
        """Only the owner sets buying rules. A chef's "Royal se mat lo" used to change which supplier
        the planner picks; now it is kept as a suggestion the owner can turn into a rule (Edit)."""
        what = ev.summary.split(": ", 1)[-1].rstrip(".")
        return dataclasses.replace(ev, kind="note", event_id=ev.event_id.replace("-rule-", "-note-", 1),
                                   summary=f"Suggested rule (needs the owner): {what}.", data={})

    async def preview_note(self, text: str, author: str = "Ravi (owner)", role: str = "owner") -> MemoryEvent:
        """What a message would be saved as. Nothing is saved."""
        ev = await extract_note(text, catalog.DEMO_TODAY, author, self.now_label(), self.llm)
        return self._as_suggestion(ev) if ev.kind == "rule" and role != "owner" else ev

    async def remember(self, text: str, author: str = "Ravi (owner)", role: str = "owner") -> MemoryEvent:
        ev = await self.preview_note(text, author, role)
        await self.memory.retain([ev])
        return ev

    async def save_checked(self, text: str, kind: str, data: dict, author: str, role: str = "owner",
                           summary: str | None = None) -> MemoryEvent:
        """Save a note as the person checked (and maybe fixed) it on the preview card."""
        ev = build_event(text, kind, data, day=catalog.DEMO_TODAY, author=author, time=self.now_label(),
                         summary=summary)
        if ev.kind == "rule" and role != "owner":
            ev = self._as_suggestion(ev)
        await self.memory.retain([ev])
        return ev

    # -- fixing and deleting memories ---------------------------------------------------

    @staticmethod
    def memory_rights(ev: MemoryEvent, user: dict) -> tuple[bool, bool]:
        """(may edit, may delete). The owner: any memory (app-made ones only deleted). Everyone
        else: only what they wrote themselves today."""
        system = ev.kind in SYSTEM_KINDS or ev.data.get("source") == "bill-scan"
        if user["role"] == "owner":
            return not system, True
        mine_today = ev.author == ops.author_of(user) and ev.day == catalog.DEMO_TODAY and not system
        return mine_today, mine_today

    def memory_item(self, ev: MemoryEvent, user: dict) -> dict:
        can_edit, can_delete = self.memory_rights(ev, user)
        return {**evidence([ev])[0], "event_id": ev.event_id, "kind": ev.kind,
                "kind_label": KIND_LABELS.get(ev.kind, ev.kind.replace("_", " ").capitalize()),
                "data": dict(ev.data), "edited_by": ev.data.get("edited_by"),
                "can_edit": can_edit, "can_delete": can_delete}

    async def find_memory(self, event_id: str) -> MemoryEvent | None:
        return next((e for e in await self.events(catalog.HISTORY_WEEKS) if e.event_id == event_id), None)

    async def edit_memory(self, event_id: str, kind: str, data: dict, user: dict) -> MemoryEvent:
        ev = await self.find_memory(event_id)
        if not ev:
            raise LookupError("No such memory")
        if not self.memory_rights(ev, user)[0]:
            raise PermissionError("You can only change your own notes from today.")
        if kind == "rule" and user["role"] != "owner":
            raise ValueError("Only the owner can make a buying rule.")
        keep_summary = ev.summary if kind == "note" == ev.kind else None
        new = build_event(ev.note, kind, data, day=ev.day, author=ev.author, time=ev.time,
                          event_id=ev.event_id, summary=keep_summary)  # same id: replaces the old one
        if kind == ev.kind:  # details the form doesn't show (e.g. why food was thrown away) are kept
            shown = {key for key, _, _ in NOTE_FIELDS.get(kind, [])} | {"due", "minutes_late", "edited_by"}
            new.data = {**{k: v for k, v in ev.data.items() if k not in shown}, **new.data}
        new.data["edited_by"] = ops.author_of(user)
        await self.memory.retain([new])
        return new

    async def delete_memory(self, event_id: str, user: dict) -> MemoryEvent:
        ev = await self.find_memory(event_id)
        if not ev:
            raise LookupError("No such memory")
        if not self.memory_rights(ev, user)[1]:
            raise PermissionError("You can only delete your own notes from today.")
        await self.memory.delete(event_id)
        log.info("Memory %s deleted by %s", event_id, ops.author_of(user))
        return ev

    # -- the live day (always the demo 'today', with all memory) -------------------

    async def today_index(self) -> tuple[list[MemoryEvent], Index]:
        evs = await self.events(catalog.HISTORY_WEEKS)
        return evs, Index.build(evs)

    async def stock(self) -> dict:
        _, idx = await self.today_index()
        return analytics.live_stock(self.db, idx, catalog.DEMO_TODAY, self.now())

    async def prep(self) -> dict:
        evs, idx = await self.today_index()
        return analytics.prep_plan(self.db, evs, idx, catalog.DEMO_TODAY, self.now())

    async def rush(self, week: int) -> dict:
        return analytics.rush_hours(self.db, self.as_of(week))

    async def popular(self, week: int, money: bool) -> dict:
        return analytics.popular(self.db, self.as_of(week), money)

    async def usage(self, week: int) -> dict:
        idx = Index.build(await self.events(week))
        return analytics.usage(self.db, idx, self.as_of(week))

    async def scorecard(self, week: int) -> dict:
        idx = Index.build(await self.events(week))
        return suggest.supplier_scorecard(self.db, idx, self.as_of(week))

    async def ideas(self, week: int) -> dict:
        idx = Index.build(await self.events(week))
        return suggest.dish_ideas(self.db, idx, self.as_of(week))

    async def deliveries(self, money: bool) -> dict:
        evs, _ = await self.today_index()
        return ops.deliveries_today(self.db, evs, catalog.DEMO_TODAY, money)

    async def receive(self, po_id: int, billed: float, received: float, arrived: str, quality: str,
                      note: str, user: dict) -> dict:
        po, evs = ops.receive(self.db, po_id, billed, received, arrived, quality, note, user, catalog.DEMO_TODAY)
        if evs:
            await self.memory.retain(evs)
        return {"delivery": po, "remembered": [e.to_dict() for e in evs]}

    async def buy_list(self) -> dict:
        evs, idx = await self.today_index()
        return ops.buy_list(self.db, evs, idx, catalog.DEMO_TODAY, self.now())

    async def place_orders(self) -> dict:
        buy = await self.buy_list()
        if buy["placed"]:
            raise ValueError(f"Orders for {buy['target_label']} were already placed")
        return {"placed": ops.place_orders(self.db, buy), "messages": buy["messages"]}

    def take_order(self, body: dict, user: dict) -> dict:
        channel, table, items, note = ops.check_order(body)
        h, m = self.now()
        oid = self.db.add_order(catalog.DEMO_TODAY, f"{h:02d}:{m:02d}", channel, table, items, note,
                                ops.author_of(user))
        for d, q in items.items():
            self.db.add_live_sale(catalog.DEMO_TODAY, h, d, q)
        return self.db.order(oid)

    def set_order_status(self, oid: int, status: str, role: str) -> dict:
        o = self.db.order(oid)
        if not o or o["day"] != catalog.DEMO_TODAY.isoformat():
            raise LookupError("No such order today")
        if status not in ops.ORDER_FLOW.get(o["status"], set()):
            raise ValueError(f"Can't go from {o['status']} to {status}")
        if role == "chef" and status not in ("cooking", "ready"):
            raise PermissionError("The kitchen can only mark orders cooking or ready")
        self.db.set_order_status(oid, status)
        if status == "cancelled":  # it never sold
            h = int(o["time"][:2])
            for d, q in o["items"].items():
                self.db.add_live_sale(catalog.DEMO_TODAY, h, d, -q)
        return self.db.order(oid)

    async def search(self, query: str, week: int, limit: int = 6) -> list[dict]:
        hits = await self.memory.recall(query, self._memory_as_of(week), limit)
        return [h.to_dict() for h in hits]

    async def ask(self, question: str, week: int) -> dict:
        """A 'why' question: Hindsight reflects over memory; offline, show the closest memories."""
        as_of = self._memory_as_of(week)
        hits = await self.search(question, week, limit=5)
        answer = await self.memory.reflect(question, as_of)
        return {"answer": answer, "source": "hindsight-reflect" if answer else "memories", "memories": hits}

    async def supplier(self, code: str, week: int) -> dict:
        week = self.clamp_week(week)
        idx = Index.build(await self.events(week))
        return supplier_report(self.db, idx, code, self.as_of(week))

    async def import_pos(self, text: str) -> int:
        return self.db.import_pos_csv(text)

    # -- bill scanning (owner + stores) ------------------------------------------------
    # read_bill: the AI (or the offline parser) reads the bill; nothing is saved.
    # check_bill: code decides the store and the cost and checks the bill; again after every edit.
    # save_bill: logs the bill and its expiry rows, and teaches memory the purchase and any price rise.

    async def read_bill(self, raw: bytes | None, content_type: str, text: str, user: dict) -> dict:
        draft = await bills.read_bill(raw, content_type, text, self.llm)
        return bills.settle(draft, self.db, catalog.DEMO_TODAY, self.now_label(), ops.author_of(user))

    def check_bill(self, body: dict, user: dict) -> dict:
        return bills.settle(bills.draft_from_form(body), self.db, catalog.DEMO_TODAY, self.now_label(),
                            ops.author_of(user))

    async def save_bill(self, body: dict, user: dict) -> dict:
        bill = self.check_bill(body, user)
        if not bill["store"]:
            raise ValueError("Which store is this bill from? Type the store's name.")
        if not bill["total"]:
            raise ValueError("Type the total you paid: no prices were found on the bill.")
        # Saving the same bill twice used to count the money twice (and any price rise twice).
        if bill["duplicate"] and not body.get("allow_duplicate"):
            d = bill["duplicate"]
            raise bills.DuplicateBill(f"This bill looks already saved ({d['day']} {d['time']}). "
                                      "Save it again only if it is a different bill.")
        return await self._save(bill, user)

    async def scan_bill(self, raw: bytes | None, content_type: str, text: str, user: dict) -> dict:
        """Read and save in one step, without the review screen (for API clients and quick logging)."""
        draft = await bills.read_bill(raw, content_type, text, self.llm)
        bill = bills.settle(draft, self.db, catalog.DEMO_TODAY, self.now_label(), ops.author_of(user))
        if bill["duplicate"]:
            # The one-step scan has no review screen to ask on, so a repeat is reported, not saved.
            return {**bill, "id": bill["duplicate"]["id"], "saved": False, "remembered": []}
        return await self._save(bill, user)

    async def _save(self, bill: dict, user: dict) -> dict:
        who = ops.author_of(user)
        bill = {**bill, "day": catalog.DEMO_TODAY.isoformat(), "time": self.now_label(), "created_by": who}
        bill["id"] = self.db.add_bill(bill)
        evs = bills.memory_events(bill, who, catalog.DEMO_TODAY, self.now_label())
        if evs:
            await self.memory.retain(evs)
        return {**bill, "saved": True, "remembered": [e.to_dict() for e in evs]}

    async def bill_log(self) -> dict:
        """The expiry log (newest first, with each item's status against the demo today), the scanned
        bills, and what was spent: by store and by kind of item."""
        today = catalog.DEMO_TODAY
        rows = []
        for r in self.db.bill_scans():
            d = dict(r)
            expiry = date.fromisoformat(d["expiry"]) if d.get("expiry") else None
            days_left = (expiry - today).days if expiry else None
            d["days_left"] = days_left
            d["status"] = ("expired" if days_left is not None and days_left < 0
                           else "expiring" if days_left is not None and days_left <= bills.EXPIRING_DAYS
                           else "fresh")
            rows.append(d)
        saved = self.db.bills()
        return {"today": today.isoformat(), "rows": rows, "bills": saved, "spend": bills.spend_summary(saved),
                "suppliers": [s["name"] for s in catalog.SUPPLIERS.values()]}

    # -- demo data ---------------------------------------------------------

    async def load_demo_if_empty(self) -> dict | None:
        """Fill an empty database with the demo restaurant (first run, a database from before v2,
        or a fresh server copy: on Vercel every copy starts with an empty disk). Memories already in
        Hindsight are kept, so a new copy never wipes what the kitchen taught it."""
        if self.db.last_sales_day() and self.db.stock_count(catalog.DEMO_TODAY):
            return None
        keep = isinstance(self.memory, HindsightMemory) and await self.memory.has_memories()
        return await self.seed(reset=True, keep_memory=keep)

    async def seed(self, reset: bool = True, log=print, keep_memory: bool = False) -> dict:
        """Load the demo. keep_memory: Hindsight already has the demo's memories, so only the
        local database and the local copy of memory are refilled."""
        h = generate()
        if reset:
            self.db.reset()
            if keep_memory:
                await self.memory.mirror.reset()
            else:
                await self.memory.reset()
        self.db.add_sales(h.sales)
        self.db.add_hourly(h.hourly)
        self.db.add_deliveries(h.deliveries)
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.db.export_pos_csv(self.settings.data_dir / "pos_sales_export.csv")
        log(f"Sales: {len(h.sales)} rows, bills: {len(h.deliveries)} rows. Saving {len(h.events)} kitchen messages to memory...")
        if keep_memory:
            await self.memory.mirror.retain(h.events)
            self.memory._list_cache.clear()
        else:
            await self.memory.retain(h.events)
        today = ops.seed_today(self.db, h.events, catalog.DEMO_TODAY, self.now())
        log(f"Today ({catalog.fmt_day(catalog.DEMO_TODAY)}, clock {self.now_label()}): {today['orders']} orders so far, "
            f"{today['purchase_orders']} items ordered from suppliers.")
        status = self.memory.status()
        log(f"Memory: {status['detail']}")
        return {"sales": len(h.sales), "deliveries": len(h.deliveries), "memories": len(h.events), "memory": status}


def is_local(memory) -> bool:
    return isinstance(memory, LocalMemory)
