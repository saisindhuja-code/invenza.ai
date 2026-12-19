"""The chat agent. With Groq it calls tools; without it, a keyword router answers.

Either way, numbers only ever come from the tools (planner, brief, memory).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta

from . import catalog
from .llm import invented_numbers, looks_broken
from .memory import _tokens
from .notes import _find_supplier, _find_weekday, detect_kind
from .ops import author_of
from .service import KitchenService

log = logging.getLogger(__name__)

TOOLS = [
    {"type": "function", "function": {
        "name": "plan_order",
        "description": "What to order for a day: quantity per ingredient, supplier, and the reasons from memory. "
                       "Use for any 'what/how much should I order' question.",
        "parameters": {"type": "object", "properties": {
            "weekday": {"type": "string", "enum": catalog.WEEKDAYS + ["tomorrow"],
                        "description": "Day to order for. Default: Fri."}}},
    }},
    {"type": "function", "function": {
        "name": "weekly_brief",
        "description": "Last week in rupees: money made, money lost and why, best night, one action.",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "search_memory",
        "description": "Find past kitchen messages and events by meaning, e.g. 'paneer thrown away'.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "ask_memory",
        "description": "Ask the memory a 'why' or 'what keeps happening' question; it reasons over everything it remembers.",
        "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
    }},
    {"type": "function", "function": {
        "name": "remember",
        "description": "Save something that happened in the kitchen or a rule from the owner, in the person's exact words: "
                       "a run-out, food thrown away, a late or short delivery, a price change, a busy night, or "
                       "'don't buy X from Y'.",
        "parameters": {"type": "object", "properties": {
            "note": {"type": "string", "description": "The message exactly as written."},
            "author": {"type": "string", "description": "Who said it, default 'Ravi (owner)'."}},
            "required": ["note"]},
    }},
    {"type": "function", "function": {
        "name": "supplier_report",
        "description": "How reliable a supplier has been: deliveries, late, short, rules.",
        "parameters": {"type": "object", "properties": {
            "supplier": {"type": "string", "enum": list(catalog.SUPPLIERS),
                         "description": "A Sri Lakshmi Poultry, B Royal Chicken Centre, C Sai Krishna Dairy, "
                                        "D Fresh Farm Traders, E Annapurna Wholesale"}},
            "required": ["supplier"]},
    }},
    {"type": "function", "function": {
        "name": "stock_now",
        "description": "What is in the kitchen right now, what is still to arrive, and what will run out today.",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "prep_today",
        "description": "Today's prep: plates expected per dish (lunch and dinner), table bookings, the peak hour.",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "recent_bills",
        "description": "Scanned purchase bills: which store, when, how much, whether the lines added up, "
                       "price rises found, and spend by store. Use for 'how much did we spend', 'kharcha', "
                       "'which bills', 'where did we buy X'.",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "buy_list",
        "description": "Tomorrow's purchase list: what to buy from which supplier, how much, and today's deliveries.",
        "parameters": {"type": "object", "properties": {}},
    }},
]

# Who may use which tool. Money and sales stay with the owner.
ROLE_TOOLS = {
    "owner": ["plan_order", "weekly_brief", "search_memory", "ask_memory", "remember", "supplier_report",
              "stock_now", "prep_today", "buy_list", "recent_bills"],
    "chef": ["prep_today", "stock_now", "search_memory", "remember"],
    "worker": ["buy_list", "stock_now", "supplier_report", "search_memory", "remember", "recent_bills"],
}
ROLE_KINDS = {
    "chef": {"stockout", "waste", "event_demand", "quality", "note", "rule"},
    "worker": {"late_delivery", "short_weight", "quality", "price_change", "rule", "note", "purchase"},
}
OWNER = {"username": "ravi", "name": catalog.RESTAURANT["owner"], "role": "owner"}
# Money words a chef's answer must not contain (English, Hinglish, Hindi, Kannada). It used to miss
# "rupaye", "रुपये" and "INR", so an AI answer in Hindi could show the chef the owner's figures.
_MONEY = re.compile(r"(₹|\brs\.?\s*\d|\brupees?\b|\brupa[iy]\w*|\brupye\b|\binr\b|lakh|रुपय|रुपए|रुपये|रूपय|लाख|ರೂ|\d\s*/-)",
                    re.I)


def tools_for(role: str) -> list[dict]:
    names = ROLE_TOOLS.get(role, [])
    return [t for t in TOOLS if t["function"]["name"] in names]


TOOL_NAMES = [t["function"]["name"] for t in TOOLS]


def _is_tool_error(err: Exception) -> bool:
    text = str(err).lower()
    return "tool_use_failed" in text or "tool call validation failed" in text


def _short(err: Exception) -> str:
    text = str(err)
    m = re.search(r"tool call validation failed:?\s*([^'\"}]*(?:'[^']*'[^'\"}]*)?)", text)
    return (m.group(1) if m else text)[:200].strip()


SYSTEM = """You are Invenza.ai, the kitchen memory and ordering assistant of {name}, a {seats}-seat restaurant in {city}. You are talking to {person}.
Today is {today}, the time is {clock}. {memory_scope}
Suppliers: A Sri Lakshmi Poultry, B Royal Chicken Centre, C Sai Krishna Dairy, D Fresh Farm Traders, E Annapurna Wholesale.{role_rule}
Rules:
- Reply in the language the person writes in (English, Hindi or Hinglish). At most 6 short lines. Plain words, rupees, no tables.
- Every number and fact must come from a tool result. Copy numbers exactly as the tool wrote them: never invent, round, add up, or turn them into ranges ("15-20"). Order counts are orders, not kg.
- For "why" questions: give the most relevant 'patterns' sentence from ask_memory, keeping its wording and numbers, then one dated example. Never mix numbers from different sentences (the usual order in kg is not the amount missing).
- When someone reports something that happened or gives a rule, call remember with their exact words, then confirm in one line.
- For ordering questions call plan_order and give the quantity, the supplier and the main reason with the date of the past event.
- Point to past events by date as evidence ("on Fri 15 May chicken ran out at 8:40pm")."""

ROLE_RULES = {
    "owner": "",
    "chef": ("\nThis person works in the kitchen. Help with prep, stock and run-outs. Never talk about money, prices, "
             "sales in rupees, profit or suppliers' rates; if asked, say the owner sees those."),
    "worker": ("\nThis person buys and receives supplies. Help with what to buy, deliveries, weighing and quality. "
               "Supplier rates are fine, but never talk about the restaurant's sales, revenue, profit or money lost; "
               "if asked, say the owner sees those."),
}


def _weekday_index(name: str | None, week_as_of) -> int | None:
    if not name:
        return None
    name = name.strip().lower()
    if name in ("tomorrow", "kal"):
        return (week_as_of + timedelta(days=1)).weekday()
    short = name[:3].title()  # models may send "Friday" or "friday" instead of "Fri"
    return catalog.WEEKDAYS.index(short) if short in catalog.WEEKDAYS else None


def _compact_plan(p: dict) -> dict:
    """Small enough to keep Groq token use low: full detail only where memory changed something."""
    detailed, plain = [], []
    for l in p["lines"]:
        if l["reasons"] or l["warnings"]:
            detailed.append({
                "item": l["name"], "unit": l["unit"], "usual": l["usual"], "recommended": l["recommended"],
                "supplier": l["supplier"]["name"], "cost_rs": l["cost"],
                "reasons": [r["text"] + (f" (e.g. {r['evidence'][0]['day_label']}: \"{r['evidence'][0]['note']}\")"
                                         if r["evidence"] else "") for r in l["reasons"]],
                "warnings": [w["text"] for w in l["warnings"]],
            })
        else:
            plain.append(f"{l['name']} {l['recommended']:g} {l['unit']}")
    return {"for": p["target_label"], "event": p["event"]["label"] if p["event"] else None,
            "headline": p["headline"], "changed_by_memory": detailed, "other_items": ", ".join(plain),
            "total_cost_rs": p["total_cost"]}


class Agent:
    def __init__(self, svc: KitchenService):
        self.svc = svc

    async def run_tool(self, name: str, args: dict, week: int, message: str = "",
                       user: dict | None = None) -> tuple[dict, dict | None]:
        """Returns (result for the model, memory event saved if any)."""
        user = user or OWNER
        role = user["role"]
        if name not in ROLE_TOOLS.get(role, []):
            return {"error": f"{name} is not available to this person. Use only: {', '.join(ROLE_TOOLS[role])}"}, None
        as_of = self.svc.as_of(week)
        if name == "plan_order":
            # Models sometimes leave the day out: then take it from the person's own words.
            day = args.get("weekday") or _find_weekday(message) or (
                "tomorrow" if re.search(r"\b(kal|tomorrow)\b", message.lower()) else None)
            p = await self.svc.plan(week, _weekday_index(day, as_of))
            return _compact_plan(p), None
        if name == "weekly_brief":
            b = await self.svc.brief(week)
            return {"brief": b["text"]}, None
        if name == "search_memory":
            hits = await self.svc.search(args.get("query", ""), week, limit=10)
            if role in ROLE_KINDS:
                hits = [h for h in hits if h.get("kind") in ROLE_KINDS[role]][:6]
            return {"memories": hits[:6]}, None
        if name == "ask_memory":
            question = args.get("question", "")
            a = await self.svc.ask(question, week)
            q = _tokens(question)
            lessons = [l["text"] for l in (await self.svc.lessons(week))["lessons"]]
            ranked = sorted(lessons, key=lambda t: len(q & _tokens(t)), reverse=True)
            examples = [f"{m['day_label']}: {m['text']}" for m in a["memories"][:3]]
            return {"answer": a["answer"], "patterns": ranked[:3], "examples": examples}, None
        if name == "remember":
            ev = await self.svc.remember(args.get("note", "") or message, author_of(user), role)
            return {"saved": True, "kind": ev.kind, "summary": ev.summary}, ev.to_dict()
        if name == "stock_now":
            st = await self.svc.stock()
            rows = st["rows"] if role != "worker" else [r for r in st["rows"] if r["status"] != "ok"]
            return {"time": st["now"], "alerts": [a["text"] for a in st["alerts"]],
                    "items": [f"{r['name']}: {r['left']:g} {r['unit']} left" + (f", {r['pending']:g} to arrive" if r["pending"] else "")
                              + (f", runs out about {r['runout']}" if r["runout"] else "") for r in rows]}, None
        if name == "prep_today":
            pr = await self.svc.prep()
            return {"day": pr["label"], "event": pr["event"], "peak_hour": pr["peak"],
                    "plates_expected": {d["name"]: f"{d['expected']} ({d['lunch']} lunch, {d['dinner']} dinner, {d['sold']} sold so far)"
                                        for d in pr["dishes"]},
                    "bookings": [f"{b['time']} party of {b['party']}" + (f" ({b['notes']})" if b["notes"] else "") for b in pr["bookings"]],
                    "memory_notes": [n["text"] for n in pr["notes"]]}, None
        if name == "buy_list":
            b = await self.svc.buy_list()
            d = await self.svc.deliveries(money=True)
            return {"for": b["target_label"], "already_placed": b["placed"],
                    "buy": [f"{l['name']} {l['qty']:g} {l['unit']} from {l['supplier_name']} at Rs {l['price']:g}/{l['unit']}"
                            + (f" ({l['in_stock']:g} still in stock)" if l["in_stock"] else "") for l in b["lines"] if l["qty"] > 0],
                    "checks": sorted({c for l in b["lines"] for c in l["checks"]}),
                    "deliveries_today": [f"{r['supplier_name']} {r['ingredient_name']} {r['qty']:g} {r['unit']}: {r['status']}"
                                         for r in d["rows"]]}, None
        if name == "recent_bills":
            return _bills_summary(await self.svc.bill_log()), None
        if name == "supplier_report":
            code = args.get("supplier", "")
            if code not in catalog.SUPPLIERS:
                return {"error": "unknown supplier"}, None
            return await self.svc.supplier(code, week), None
        return {"error": f"unknown tool {name}"}, None

    async def reply(self, message: str, week: int, history: list[dict] | None = None,
                    user: dict | None = None) -> dict:
        user = user or OWNER
        week = self.svc.clamp_week(week)
        if self.svc.llm.enabled:
            saved: list[dict] = []  # filled by _reply_llm as tools run, so it survives an error
            try:
                out = await self._reply_llm(message, week, history or [], user, saved)
            except Exception as err:  # noqa: BLE001 - e.g. Groq 'tool_use_failed'; fall back, never crash
                log.warning("LLM agent failed (%s); using the offline router", err)
                # If the AI already saved the note before failing (a 429 on the next call is common),
                # don't save it a second time.
                out = await self._reply_offline(message, week, allow_save=not saved, user=user)
                if saved:
                    out["saved"] = saved
                    out["tools"] = ["remember"] + [t for t in out["tools"] if t != "remember"]
                    if not out["reply"].startswith("Saved to memory"):
                        out["reply"] = f"Saved to memory.\n\n{saved[-1]['summary']}\n\n{out['reply']}"
                out["note"] = f"AI unavailable ({type(err).__name__}), answered with built-in rules."
        else:
            out = await self._reply_offline(message, week, user=user)
        if user["role"] == "chef" and _MONEY.search(out["reply"]):
            out["reply"] = "That's for the owner. I can help with prep, stock and run-outs."
        return out

    async def _reply_llm(self, message: str, week: int, history: list[dict], user: dict,
                         saved: list[dict] | None = None) -> dict:
        r = catalog.RESTAURANT
        role = user["role"]
        tools = tools_for(role)
        names = [t["function"]["name"] for t in tools]
        scope = ("Memory covers everything up to today." if week >= catalog.HISTORY_WEEKS else
                 f"Replay mode: you only remember up to {catalog.fmt_day(self.svc.as_of(week))}.")
        person = (f"{user['name']}, the owner" if role == "owner" else
                  f"{user['name']}, who works in the kitchen" if role == "chef" else
                  f"{user['name']}, who buys and receives supplies")
        messages = [{"role": "system", "content": SYSTEM.format(
            name=r["name"], seats=r["seats"], city=r["city"], person=person, clock=self.svc.now_label(),
            today=catalog.fmt_day(catalog.DEMO_TODAY) + " 2026", memory_scope=scope, role_rule=ROLE_RULES[role])}]
        history = [h for h in history if h.get("role") in ("user", "assistant") and isinstance(h.get("content"), str)]
        # Older pages put the new message into the history before sending it: don't send it twice.
        if history and history[-1]["role"] == "user" and history[-1]["content"].strip() == message.strip():
            history = history[:-1]
        for h in history[-8:]:
            messages.append({"role": h["role"], "content": h["content"][:2000]})
        messages.append({"role": "user", "content": message})

        used = []
        saved = saved if saved is not None else []
        facts = [message]  # every number in the reply must appear in the question or a tool result
        tool_retries, retried_numbers = 0, False
        for _ in range(8):
            try:
                msg = await self.svc.llm.complete(messages, tools=tools)
            except Exception as err:  # noqa: BLE001
                # Groq rejects a broken tool call with a 400 ('tool_use_failed', or 'tool call validation
                # failed' for a made-up tool name or bad arguments). Say what went wrong and retry, twice at most.
                if _is_tool_error(err) and tool_retries < 2:
                    tool_retries += 1
                    log.info("Tool call rejected (%s); retrying", err)
                    messages.append({"role": "system", "content": (
                        f"Your last tool call was rejected: {_short(err)}. Call only these tools, with these "
                        f"exact names: {', '.join(names)}. Or answer without a tool.")})
                    continue
                raise
            calls = msg.tool_calls or []
            if not calls:
                reply = (msg.content or "").strip()
                bad = invented_numbers(reply, "\n".join(facts))
                broken = looks_broken(reply)
                if reply and not bad and not broken:
                    return {"reply": reply, "tools": used, "saved": saved, "by": "groq"}
                if not retried_numbers:
                    retried_numbers = True
                    fix = (f"Check: these numbers are not in any tool result: {', '.join(sorted(bad))}. "
                           "Rewrite the answer using only numbers that appear in the tool results, "
                           "copied exactly. Same language, same length.") if bad else (
                        "Your answer repeated itself. Answer again in at most 6 short lines, "
                        "saying each thing once.")
                    messages += [{"role": "assistant", "content": reply[:1500]},
                                 {"role": "user", "content": fix}]
                    continue
                out = await self._reply_offline(message, week, allow_save=False, user=user)
                out["tools"] = used
                out["saved"] = saved
                out["note"] = (f"The AI's answer had numbers not found in memory ({', '.join(sorted(bad))}), so the built-in answer is shown."
                               if bad else "The AI's answer came out garbled twice, so the built-in answer is shown.")
                return out
            messages.append({"role": "assistant", "content": msg.content or "",
                             "tool_calls": [{"id": c.id, "type": "function",
                                             "function": {"name": c.function.name, "arguments": c.function.arguments}}
                                            for c in calls]})
            for c in calls:
                try:
                    args = json.loads(c.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                result, ev = await self.run_tool(c.function.name, args, week, message, user)
                used.append(c.function.name)
                if ev:
                    saved.append(ev)
                content = json.dumps(result, ensure_ascii=False, default=str)[:3500]
                facts.append(content)
                messages.append({"role": "tool", "tool_call_id": c.id, "content": content})
        return {"reply": "Sorry, I got stuck. Please ask again in fewer words.", "tools": used, "saved": saved, "by": "groq"}

    # -- offline -------------------------------------------------------------

    async def _reply_offline(self, message: str, week: int, allow_save: bool = True,
                             user: dict | None = None) -> dict:
        user = user or OWNER
        role = user["role"]
        low = message.lower().strip()
        question = "?" in low or bool(re.match(r"^(why|kyun|kyu|kya|kitna|kitne|what|how|which|when|kab|kaun|show|tell|is|are|do)\b", low))
        as_of = self.svc.as_of(week)

        def out(reply: str, tool: str, saved=None, by="rules") -> dict:
            return {"reply": reply, "tools": [tool], "saved": saved or [], "by": by}

        if allow_save and not question and detect_kind(message) != "note":
            ev = await self.svc.remember(message, author_of(user), role)
            return out(f"Saved to memory.\n\n{ev.summary}\n\nI'll use this in the next order and in the Monday message.",
                       "remember", [ev.to_dict()])

        if any(w in low for w in ("stock", "bacha", "left", "khatam hoga", "run out", "kitna hai", "inventory")):
            st = await self.svc.stock()
            rows = [r for r in st["rows"] if role != "worker" or r["status"] != "ok"]
            lines = [f"**Stock at {st['now']}**", ""]
            lines += [f"• ⚠ {a['text']}" for a in st["alerts"]]
            lines += [f"• {r['name']}: {r['left']:g} {r['unit']} left" + (f" (+{r['pending']:g} to arrive)" if r["pending"] else "")
                      for r in rows if r["status"] == "ok"][:8]
            return out("\n".join(lines), "stock_now")

        if role != "chef" and any(w in low for w in ("bills", "kharcha", "spent", "spend", "scanned", "receipt")):
            b = _bills_summary(await self.svc.bill_log())
            if not b["bills"]:
                return out("No bills scanned yet. Open *Bills & spend* and scan one.", "recent_bills")
            lines = [f"**Scanned bills: Rs {b['spent']} in all**", ""]
            lines += [f"• {x}" for x in b["bills"][:5]]
            lines += ["", "By store:"] + [f"• {x}" for x in b["by_store"][:4]]
            return out("\n".join(lines), "recent_bills")

        if role == "chef" or any(w in low for w in ("prep", "aaj kitne", "how many plates", "booking", "covers")):
            if role != "chef" or any(w in low for w in ("prep", "aaj", "today", "plates", "kitne", "booking", "covers", "kitna")):
                pr = await self.svc.prep()
                lines = [f"**Prep for {pr['label']}**" + (f" ({pr['event']})" if pr["event"] else ""), ""]
                lines += [f"• {d['name']}: about {d['expected']} plates ({d['lunch']} lunch, {d['dinner']} dinner), {d['sold']} sold so far"
                          for d in pr["dishes"]]
                lines += ["", f"Busiest hour: {pr['peak']}. Bookings: {pr['covers']['lunch']} lunch covers, {pr['covers']['dinner']} dinner covers."]
                lines += [f"• From memory: {n['text']}" for n in pr["notes"][:2]]
                return out("\n".join(lines), "prep_today")

        if role == "worker" or any(w in low for w in ("buy list", "kal kya", "kharid", "purchase")):
            if role == "worker" or "buy" in low:
                b = await self.svc.buy_list()
                lines = [f"**Buy list for {b['target_label']}**" + (" (already sent)" if b["placed"] else ""), ""]
                lines += [f"• **{l['name']}** {l['qty']:g} {l['unit']} from {l['supplier_name']} @ ₹{l['price']:g}/{l['unit']}"
                          for l in b["lines"] if l["qty"] > 0]
                checks = sorted({c for l in b["lines"] for c in l["checks"]})
                if checks:
                    lines += ["", "When it arrives:"] + [f"• {c}" for c in checks[:3]]
                return out("\n".join(lines), "buy_list")

        if role == "owner" and any(w in low for w in ("order", "mangwa", "mangaw", "kitna", "kitne", "how much", "kal ke liye", "buy for")):
            wd_name = "tomorrow" if any(w in low for w in ("kal", "tomorrow")) else _find_weekday(message)
            p = await self.svc.plan(week, _weekday_index(wd_name, as_of))
            return out(format_plan(p), "plan_order")

        if role == "owner" and any(w in low for w in ("week", "hafta", "hafte", "brief", "report", "kaisa raha", "how was", "nuksaan", "loss")):
            b = await self.svc.brief(week)
            return out(b["text"], "weekly_brief")

        sups = _find_supplier(message)
        if role != "chef" and sups and any(w in low for w in ("kaisa", "how is", "reliable", "bharosa", "report", "late", "short", "quality")):
            rep = await self.svc.supplier(sups[0], week)
            lines = [f"**{rep['name']}**", "",
                     f"• Deliveries: **{rep['deliveries']}** days",
                     f"• Late: **{rep['late']}** times",
                     f"• Short weight: **{rep['short']}** times",
                     f"• Quality complaints: **{rep.get('quality', 0)}**"]
            if rep["evidence"]:
                lines += ["", "Recent events:"] + [f"• {e['day_label']}: {e['summary']}" for e in rep["evidence"][:4]]
            return out("\n".join(lines), "supplier_report")

        if role == "owner":
            a = await self.svc.ask(message, week)
            if a["answer"]:
                return out(a["answer"], "ask_memory", by="hindsight")
            hits = a["memories"]
        else:
            hits = [h for h in await self.svc.search(message, week, limit=10) if h.get("kind") in ROLE_KINDS[role]]
        if not hits:
            return out("I don't remember anything about that yet. Tell me what happened and I'll remember it.", "search_memory")
        lines = ["**Here's what I remember:**", ""] + [f"• **{m['day_label']}**: {m['text']}" for m in hits[:5]]
        return out("\n".join(lines), "search_memory")


def _rs(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".")


def _bills_summary(log: dict) -> dict:
    """The scanned bills as short lines for the chat; every number is copied from the bill log."""
    recent = []
    for b in log["bills"][:8]:
        when = f"{catalog.fmt_day(date.fromisoformat(b['day']))} {b['time']}"
        total = f"Rs {_rs(b['total'])}" if b.get("total") else "no total"
        check = "adds up" if b["check_ok"] else "check it: " + b["check_text"]
        recent.append(f"{when}: {b.get('store') or 'Unknown store'}, {len(b['lines'])} items, {total} ({check})")
    spend = log["spend"]
    return {"spent": _rs(spend["total"]), "bills": recent,
            "by_store": [f"{s['store']}: Rs {_rs(s['total'])} over {s['bills']} bill{'s' if s['bills'] != 1 else ''}"
                         for s in spend["by_store"]],
            "by_category": [f"{c['category']}: Rs {_rs(c['total'])}" for c in spend["by_category"]]}


def format_plan(p: dict) -> str:
    """The full order: every item with quantity, supplier and cost, the total, then only the reasons
    for what memory changed."""
    header = f"**Order for {p['target_label']}**" + (f" ({p['event']['label']})" if p["event"] else "")
    out = [header, "", p["headline"], "", "**Order list:**"]
    for l in p["lines"]:
        usual = f" (usual {l['usual']:g})" if l["usual"] is not None else ""
        out.append(f"• **{l['name']}**: {l['recommended']:g} {l['unit']} from {l['supplier']['name']}"
                   f" @ ₹{l['supplier']['price']:g}/{l['unit']}{usual} = ₹{round(l['cost']):,}")
    out += ["", f"**Total: ₹{round(p['total_cost']):,}**"]
    changed = [l for l in p["lines"] if l["reasons"] or l["warnings"]]
    if changed:
        out += ["", "**Why memory changed the order:**"]
        for l in changed:
            for r in l["reasons"][:2]:
                ev = r["evidence"][0] if r["evidence"] else None
                out.append(f"• {l['name']}: {r['text']}" + (f" (e.g. {ev['day_label']}: \"{ev['note']}\")" if ev else ""))
            for w in l["warnings"][:1]:
                out.append(f"• ⚠ {l['name']}: {w['text']}")
    return "\n".join(out)
