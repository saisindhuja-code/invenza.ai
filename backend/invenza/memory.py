"""Kitchen memory: Hindsight Cloud, with a local file as a mirror and offline fallback.

Every kitchen message becomes a MemoryEvent: the words as sent, a one-line
English summary, and a few structured details (which supplier, how many
orders were lost, ...). Hindsight stores the event with those details as
metadata, so the app can:

- recall:  find memories by meaning ("why do we run out of chicken?")
- reflect: ask Hindsight to reason over everything it remembers
- list:    pull every event of a period back out, exactly, for the numbers

Without HINDSIGHT_API_KEY the app runs on the local file only, so the team
can develop offline. The demo should always run with Hindsight.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import catalog

log = logging.getLogger(__name__)

# After a Hindsight error, use the local mirror for this long, then try Hindsight again. (One error
# used to switch the app to the mirror until the server was restarted.)
RETRY_SECONDS = 60

TAG_ALL = "invenza"

RETAIN_MISSION = (
    "This bank is the kitchen memory of Ravi's Biryani House, a 40-seat restaurant in "
    "Bengaluru. Messages come from the owner and kitchen staff, often in Hinglish. Keep "
    "what matters for ordering stock: items running out and orders lost, food thrown away, "
    "supplier problems (late, short weight, bad quality), price changes, busy nights "
    "(cricket matches, rain, festivals) and the owner's rules about suppliers. Scanned "
    "purchase bills say what was bought, from which store, at what rate and for how much."
)

REFLECT_MISSION = (
    "You are Invenza.ai, the restaurant's kitchen memory. Answer for a busy restaurant "
    "owner in short, plain sentences. Point to dates of past events as evidence. Never "
    "invent numbers that are not in the memories."
)


@dataclass
class MemoryEvent:
    """One thing that happened in the kitchen, as someone reported it."""

    event_id: str
    day: date
    kind: str  # stockout, waste, late_delivery, short_weight, event_demand, price_change, rule, note
    note: str  # the message exactly as sent
    summary: str  # one plain English line
    author: str = ""
    time: str = ""  # HH:MM the message was sent
    data: dict[str, str] = field(default_factory=dict)

    @property
    def weekday(self) -> str:
        return catalog.WEEKDAYS[self.day.weekday()]

    def metadata(self) -> dict[str, str]:
        md = {
            "event_id": self.event_id,
            "kind": self.kind,
            "date": self.day.isoformat(),
            "weekday": self.weekday,
            "author": self.author,
            "time": self.time,
            "note": self.note,
            "summary": self.summary,
        }
        md.update({k: str(v) for k, v in self.data.items()})
        return md

    @classmethod
    def from_metadata(cls, md: dict | None) -> "MemoryEvent | None":
        if not md or "event_id" not in md or "date" not in md:
            return None
        base = {"event_id", "kind", "date", "weekday", "author", "time", "note", "summary"}
        try:
            day = date.fromisoformat(str(md["date"]))
        except ValueError:
            return None
        data = {k: str(v) for k, v in md.items() if k not in base}
        if str(md.get("kind")) == "rule" and md.get("weekday"):
            # A rule's own day ("not Royal on Fridays") is saved under 'weekday', where it replaces the
            # weekday the rule was given on. Without this, a reloaded rule would apply to every day.
            data["weekday"] = str(md["weekday"])
        return cls(
            event_id=str(md["event_id"]),
            day=day,
            kind=str(md.get("kind", "note")),
            note=str(md.get("note", "")),
            summary=str(md.get("summary", "")),
            author=str(md.get("author", "")),
            time=str(md.get("time", "")),
            data=data,
        )

    def content(self) -> str:
        """The text Hindsight reads when it stores this memory."""
        who = f"{self.author} said" if self.author else "Kitchen note"
        when = f"{catalog.WEEKDAY_NAMES[self.day.weekday()]} {self.day.isoformat()}"
        if self.time:
            when += f" at {self.time}"
        return f'On {when}, {who}: "{self.note}" Meaning: {self.summary}'

    def timestamp(self) -> str:
        hh, mm = (self.time or "12:00").split(":")
        return datetime(self.day.year, self.day.month, self.day.day, int(hh), int(mm)).isoformat()

    def to_dict(self) -> dict:
        return self.metadata()

    def num(self, key: str, default: float = 0.0) -> float:
        try:
            return float(self.data.get(key, default))
        except (TypeError, ValueError):
            return default


@dataclass
class MemoryHit:
    text: str
    day: date | None
    event: MemoryEvent | None = None
    source: str = "local"

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "date": self.day.isoformat() if self.day else None,
            "day_label": catalog.fmt_day(self.day) if self.day else None,
            "kind": self.event.kind if self.event else None,
            "note": self.event.note if self.event else None,
            "author": self.event.author if self.event else None,
            "source": self.source,
        }


def _visible(event: MemoryEvent, as_of: date | None) -> bool:
    return as_of is None or event.day <= as_of


def _week_tags(as_of: date) -> list[str]:
    last = catalog.week_of(as_of)
    return [f"week-{w:02d}" for w in range(1, last + 1)]


# Words people use in kitchen messages, mapped to the words in summaries.
_SYNONYMS = {
    "khatam": "ran out", "finish": "ran out", "finished": "ran out", "stockout": "ran out",
    "kharab": "spoiled", "phenk": "thrown away", "waste": "thrown away", "wasted": "thrown away",
    "der": "late", "late": "late", "kam": "short", "short": "short",
    "match": "ipl match", "ipl": "ipl match", "baarish": "rain", "barish": "rain",
    "rate": "price", "mehnga": "price", "price": "price",
    "kyun": "", "kyu": "",
}


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-zA-Z]+", text.lower())
    out: set[str] = set()
    for w in words:
        if w in catalog.INGREDIENT_ALIASES:
            out.add(catalog.INGREDIENT_ALIASES[w])
        if w in _SYNONYMS:
            out.update(_SYNONYMS[w].split())
        if len(w) >= 3:
            out.add(w)
    return out


class LocalMemory:
    """Memory kept in a JSON file. Used offline, and as Hindsight's mirror."""

    mode = "local"

    def __init__(self, path: Path):
        self.path = path
        self._events: dict[str, MemoryEvent] = {}
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            for md in raw:
                ev = MemoryEvent.from_metadata(md)
                if ev:
                    self._events[ev.event_id] = ev

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = [e.metadata() for e in sorted(self._events.values(), key=lambda e: (e.day, e.time))]
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    async def setup(self) -> None:
        return None

    def status(self) -> dict:
        return {"mode": "local", "ok": True, "detail": "Offline memory (local file). Set HINDSIGHT_API_KEY to use Hindsight."}

    async def reset(self) -> None:
        self._events = {}
        self._save()

    async def retain(self, events: list[MemoryEvent]) -> None:
        """Save events; one with an event_id already here replaces it (that is how an edit is saved)."""
        for ev in events:
            self._events[ev.event_id] = ev
        self._save()

    async def delete(self, event_id: str) -> bool:
        if self._events.pop(event_id, None) is None:
            return False
        self._save()
        return True

    async def list_events(self, as_of: date | None = None, kinds: set[str] | None = None) -> list[MemoryEvent]:
        out = [e for e in self._events.values() if _visible(e, as_of) and (not kinds or e.kind in kinds)]
        return sorted(out, key=lambda e: (e.day, e.time))

    async def recall(self, query: str, as_of: date | None = None, limit: int = 6) -> list[MemoryHit]:
        q = _tokens(query)
        scored = []
        for ev in self._events.values():
            if not _visible(ev, as_of):
                continue
            words = _tokens(" ".join([ev.note, ev.summary, ev.kind.replace("_", " ")] + list(ev.data.values())))
            score = len(q & words)
            if score:
                scored.append((score, ev.day, ev))
        scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return [MemoryHit(text=ev.summary, day=ev.day, event=ev, source="local") for _, _, ev in scored[:limit]]

    async def reflect(self, question: str, as_of: date | None = None) -> str | None:
        return None  # only Hindsight can reflect; the app falls back to its own lessons

    async def count(self, as_of: date | None = None) -> int:
        return len([e for e in self._events.values() if _visible(e, as_of)])


class HindsightMemory:
    """Hindsight Cloud (or a self-hosted Hindsight), mirrored to a local file."""

    mode = "hindsight"

    def __init__(self, base_url: str, api_key: str | None, bank_id: str, mirror: LocalMemory, client=None):
        if client is None:
            from hindsight_client import Hindsight

            client = Hindsight(base_url=base_url, api_key=api_key, user_agent="invenza/0.1")
        self.client = client
        self.bank_id = bank_id
        self.mirror = mirror
        self._ok = True
        self._detail = f"Hindsight memory bank '{bank_id}'"
        self._list_cache: dict[str, list[MemoryEvent]] = {}
        self._metadata_supported: bool | None = None
        self._failed_at: float | None = None
        # Saved to the mirror but not yet sent to Hindsight (it was down): sent on the next good call.
        self._pending: dict[str, MemoryEvent] = {}
        # Deleted here but not yet in Hindsight. Kept in a file next to the mirror, so a deleted
        # memory never comes back in lists, even after a restart, while Hindsight can't be reached.
        self._deleted_path = mirror.path.with_name(mirror.path.stem + "_deleted.json")
        self._deleted: set[str] = set()
        self._delete_unsupported = False  # this Hindsight client has no delete: hide them here only
        if self._deleted_path.exists():
            try:
                self._deleted = set(json.loads(self._deleted_path.read_text(encoding="utf-8")))
            except (ValueError, OSError):
                self._deleted = set()

    def status(self) -> dict:
        return {"mode": "hindsight", "ok": self._ok, "detail": self._detail}

    def _fail(self, what: str, err: Exception) -> None:
        self._ok = False
        self._failed_at = time.monotonic()
        self._detail = f"Hindsight {what} failed: {err}. Using the local mirror."
        log.warning(self._detail)

    def _recovered(self) -> None:
        if not self._ok:
            log.info("Hindsight answered again; leaving the local mirror")
        self._ok = True
        self._failed_at = None
        self._detail = f"Hindsight memory bank '{self.bank_id}'"

    def _should_try(self) -> bool:
        """False for a short while after an error, so every page doesn't wait on a dead server."""
        return self._ok or self._failed_at is None or time.monotonic() - self._failed_at >= RETRY_SECONDS

    async def setup(self) -> None:
        try:
            await self.client.acreate_bank(
                bank_id=self.bank_id,
                retain_mission=RETAIN_MISSION,
                reflect_mission=REFLECT_MISSION,
            )
            self._recovered()
        except Exception as err:  # noqa: BLE001 - surface any client error in the UI
            self._fail("setup", err)

    async def has_memories(self) -> bool:
        """True when the bank already holds this restaurant's memories, or could not be checked:
        a bank we can't see is never wiped."""
        try:
            page = await self.client.alist_memories(bank_id=self.bank_id, limit=1, offset=0,
                                                    tags=[TAG_ALL], tags_match="any_strict")
            return page.total > 0
        except Exception as err:  # noqa: BLE001
            self._fail("list", err)
            return True

    async def reset(self) -> None:
        self._list_cache.clear()
        self._pending.clear()
        self._deleted.clear()
        self._save_deleted()
        await self.mirror.reset()
        try:
            await self.client.banks.delete_bank(self.bank_id)
        except Exception as err:  # noqa: BLE001
            log.info("delete_bank: %s", err)
        await self.setup()

    async def retain(self, events: list[MemoryEvent], batch_size: int = 20) -> None:
        """Save events. The same document_id replaces the old one in Hindsight, so this is also edit."""
        self._list_cache.clear()
        await self.mirror.retain(events)
        for ev in events:
            self._pending[ev.event_id] = ev
            if ev.event_id in self._deleted:  # saved again on purpose: no longer deleted
                self._deleted.discard(ev.event_id)
                self._save_deleted()
        await self._send_pending(batch_size)

    def _save_deleted(self) -> None:
        try:
            self._deleted_path.parent.mkdir(parents=True, exist_ok=True)
            self._deleted_path.write_text(json.dumps(sorted(self._deleted)), encoding="utf-8")
        except OSError as err:
            log.warning("Could not save the list of deleted memories: %s", err)

    async def delete(self, event_id: str) -> bool:
        found = await self.mirror.delete(event_id)
        self._list_cache.clear()
        self._pending.pop(event_id, None)
        self._deleted.add(event_id)
        self._save_deleted()
        await self._send_deletes()
        return found

    async def _send_deletes(self) -> None:
        if not self._deleted or self._delete_unsupported or not self._should_try():
            return
        for event_id in sorted(self._deleted):
            try:
                await self.client.documents.delete_document(bank_id=self.bank_id, document_id=event_id)
            except (AttributeError, TypeError) as err:
                # An older client without documents.delete_document: Hindsight itself is fine, so
                # don't fall back to the mirror for it. Deleted memories stay hidden by the list here.
                self._delete_unsupported = True
                log.warning("This Hindsight client can't delete documents (%s); deleted memories "
                            "are hidden by the app but stay in the bank.", err)
                return
            except Exception as err:  # noqa: BLE001
                if "404" not in str(err) and "not found" not in str(err).lower():
                    self._fail("delete", err)
                    return  # stays in the list, hidden, and is tried again later
            self._deleted.discard(event_id)
        self._save_deleted()
        self._recovered()

    async def _send_pending(self, batch_size: int = 20) -> None:
        """Send what Hindsight hasn't got yet. A failed batch, and every batch after it, stays pending
        (they used to be dropped: only the mirror had them, for good)."""
        await self._send_deletes()
        if not self._pending or not self._should_try():
            return
        queue = list(self._pending.values())
        for i in range(0, len(queue), batch_size):
            chunk = queue[i:i + batch_size]
            items = [
                {
                    "content": ev.content(),
                    "timestamp": ev.timestamp(),
                    "context": ("Scanned purchase bill at Ravi's Biryani House" if ev.data.get("source") == "bill-scan"
                                else "Kitchen message at Ravi's Biryani House"),
                    "metadata": ev.metadata(),
                    "tags": [TAG_ALL, catalog.week_tag(ev.day), f"kind-{ev.kind}"],
                    "document_id": ev.event_id,
                }
                for ev in chunk
            ]
            try:
                await self.client.aretain_batch(bank_id=self.bank_id, items=items)
            except Exception as err:  # noqa: BLE001
                self._fail("retain", err)
                return
            for ev in chunk:
                self._pending.pop(ev.event_id, None)

    def _tag_filter(self, as_of: date | None) -> dict:
        if as_of is None or as_of >= catalog.DEMO_TODAY:
            return {"tags": [TAG_ALL], "tags_match": "any_strict"}
        tags = _week_tags(as_of)
        return {"tags": tags or ["week-00"], "tags_match": "any_strict"}

    async def list_events(self, as_of: date | None = None, kinds: set[str] | None = None) -> list[MemoryEvent]:
        key = as_of.isoformat() if as_of else "live"
        if key in self._list_cache:
            events = self._list_cache[key]
        else:
            events, from_source = await self._list_from_hindsight(as_of)
            if from_source:  # a stand-in list from the mirror is not kept, so Hindsight is asked again
                self._list_cache[key] = events
        return [e for e in events if not kinds or e.kind in kinds]

    async def _list_from_hindsight(self, as_of: date | None) -> tuple[list[MemoryEvent], bool]:
        """(events, True when they came from the real source and may be cached)."""
        if as_of is not None and as_of < catalog.HISTORY_START:
            return [], True
        if self._metadata_supported is False:
            return await self.mirror.list_events(as_of), True
        await self._send_pending()
        if not self._should_try() or self._pending:  # down, or still missing notes the mirror has
            return await self.mirror.list_events(as_of), False
        try:
            found: dict[str, MemoryEvent] = {}
            units = 0
            offset = 0
            while True:
                page = await self.client.alist_memories(
                    bank_id=self.bank_id, limit=100, offset=offset, **self._tag_filter(as_of)
                )
                for item in page.items:
                    units += 1
                    ev = MemoryEvent.from_metadata(item.metadata)
                    if ev and _visible(ev, as_of):
                        found[ev.event_id] = ev
                offset += len(page.items)
                if not page.items or offset >= page.total:
                    break
        except Exception as err:  # noqa: BLE001
            self._fail("list", err)
            return await self.mirror.list_events(as_of), False
        self._recovered()
        if units and not found:
            # The server stored the facts but returned no metadata: the numbers come
            # from the mirror, recall and reflect still use Hindsight.
            self._metadata_supported = False
            return await self.mirror.list_events(as_of), True
        self._metadata_supported = True
        found = {k: v for k, v in found.items() if k not in self._deleted}
        # While a delete is still to be sent, don't keep the list: the next call tries the delete again.
        waiting = bool(self._deleted) and not self._delete_unsupported
        return sorted(found.values(), key=lambda e: (e.day, e.time)), not waiting

    async def recall(self, query: str, as_of: date | None = None, limit: int = 6) -> list[MemoryHit]:
        if as_of is not None and as_of < catalog.HISTORY_START:
            return []
        live = as_of is None or as_of >= catalog.DEMO_TODAY
        if not self._should_try():
            return await self.mirror.recall(query, as_of, limit)
        try:
            resp = await self.client.arecall(
                bank_id=self.bank_id,
                query=query,
                max_tokens=2048,
                budget="mid",
                types=None if live else ["world", "experience"],
                **self._tag_filter(as_of),
            )
        except Exception as err:  # noqa: BLE001
            self._fail("recall", err)
            return await self.mirror.recall(query, as_of, limit)
        self._recovered()
        hits: list[MemoryHit] = []
        seen: set[str] = set()
        for r in resp.results:
            ev = MemoryEvent.from_metadata(r.metadata)
            if ev and (not _visible(ev, as_of) or ev.event_id in self._deleted):
                continue
            key = ev.event_id if ev else r.text
            if key in seen:
                continue
            seen.add(key)
            day = ev.day if ev else _parse_day(r.occurred_start or r.mentioned_at)
            hits.append(MemoryHit(text=r.text, day=day, event=ev, source="hindsight"))
            if len(hits) >= limit:
                break
        return hits

    async def reflect(self, question: str, as_of: date | None = None) -> str | None:
        if as_of is not None and as_of < catalog.HISTORY_START:
            return None
        live = as_of is None or as_of >= catalog.DEMO_TODAY
        if not self._should_try():
            return None
        try:
            resp = await self.client.areflect(
                bank_id=self.bank_id,
                query=question,
                budget="low",
                fact_types=None if live else ["world", "experience"],
                exclude_mental_models=not live,
                **self._tag_filter(as_of),
            )
            return resp.text
        except Exception as err:  # noqa: BLE001
            self._fail("reflect", err)
            return None

    async def count(self, as_of: date | None = None) -> int:
        return len(await self.list_events(as_of))


def _parse_day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def build_memory(settings) -> LocalMemory | HindsightMemory:
    mirror = LocalMemory(settings.data_dir / "memory_mirror.json")
    if settings.hindsight_api_key or settings.hindsight_self_hosted:
        return HindsightMemory(
            base_url=settings.hindsight_base_url,
            api_key=settings.hindsight_api_key,
            bank_id=settings.hindsight_bank_id,
            mirror=mirror,
        )
    return mirror
