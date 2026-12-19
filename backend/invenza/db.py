"""The plain numbers: sales (from the POS or the order screen), supplier bills and deliveries,
stock counts, reservations, customer orders, and the app's users.

Nothing here says *why* anything happened. That lives in memory.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from datetime import date
from pathlib import Path

from . import catalog

SCHEMA = """
CREATE TABLE IF NOT EXISTS sales (
    day TEXT NOT NULL,
    dish TEXT NOT NULL,
    plates INTEGER NOT NULL,
    PRIMARY KEY (day, dish)
);
CREATE TABLE IF NOT EXISTS sales_hourly (
    day TEXT NOT NULL,
    hour INTEGER NOT NULL,
    dish TEXT NOT NULL,
    plates INTEGER NOT NULL,
    PRIMARY KEY (day, hour, dish)
);
CREATE TABLE IF NOT EXISTS deliveries (
    day TEXT NOT NULL,
    supplier TEXT NOT NULL,
    ingredient TEXT NOT NULL,
    billed_qty REAL NOT NULL,
    price REAL NOT NULL,
    PRIMARY KEY (day, supplier, ingredient)
);
CREATE TABLE IF NOT EXISTS purchase_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    supplier TEXT NOT NULL,
    ingredient TEXT NOT NULL,
    qty REAL NOT NULL,
    price REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    billed_qty REAL,
    received_qty REAL,
    arrived TEXT,
    quality TEXT,
    note TEXT,
    received_by TEXT,
    UNIQUE (day, supplier, ingredient)
);
CREATE TABLE IF NOT EXISTS stock_counts (
    day TEXT NOT NULL,
    ingredient TEXT NOT NULL,
    qty REAL NOT NULL,
    counted_by TEXT,
    PRIMARY KEY (day, ingredient)
);
CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    time TEXT NOT NULL,
    name TEXT NOT NULL,
    phone TEXT,
    party INTEGER NOT NULL,
    table_no TEXT,
    status TEXT NOT NULL DEFAULT 'booked',
    notes TEXT,
    created_by TEXT
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    time TEXT NOT NULL,
    channel TEXT NOT NULL,
    table_no TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    note TEXT,
    created_by TEXT
);
CREATE TABLE IF NOT EXISTS order_items (
    order_id INTEGER NOT NULL,
    dish TEXT NOT NULL,
    qty INTEGER NOT NULL,
    PRIMARY KEY (order_id, dish)
);
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    salt BLOB NOT NULL,
    pw_hash BLOB NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created TEXT
);
-- Logins are signed cookies (see auth.py); this only lists the ones signed out early.
CREATE TABLE IF NOT EXISTS signed_out (
    token_hash TEXT PRIMARY KEY,
    expires INTEGER NOT NULL
);
-- Bill scans (owner + stores): every item on a scanned bill, with the date and time of the
-- scan, its price, and its expiry date. Not in _DATA_TABLES: the log survives a demo reset.
CREATE TABLE IF NOT EXISTS bill_scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    time TEXT NOT NULL,
    supplier TEXT,
    ingredient TEXT NOT NULL,
    item_name TEXT NOT NULL,
    qty REAL,
    unit TEXT,
    unit_price REAL,
    amount REAL,
    expiry TEXT,
    expiry_source TEXT,
    created_by TEXT,
    bill_id INTEGER
);
-- Scanned bills (owner + stores): which store, what it cost, and whether the lines add up.
-- 'lines' holds every line as JSON, also things the kitchen doesn't track (spices, gas, packaging).
-- Like bill_scans, it survives a demo reset.
CREATE TABLE IF NOT EXISTS bills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    time TEXT NOT NULL,
    store TEXT,
    store_key TEXT,
    supplier TEXT,
    bill_no TEXT,
    bill_date TEXT,
    lines_total REAL,
    tax REAL,
    discount REAL,
    total REAL,
    total_source TEXT,
    check_ok INTEGER,
    check_text TEXT,
    payment TEXT,
    read_by TEXT,
    lines TEXT NOT NULL,
    created_by TEXT
);
"""

# Columns added after the first version; old databases get them on start-up.
_MIGRATIONS = {
    "deliveries": {"received_qty": "REAL", "arrived": "TEXT"},
    "bill_scans": {"bill_id": "INTEGER"},
}

# Tables that hold restaurant data. Users and logins survive a demo reset.
_DATA_TABLES = ["sales", "sales_hourly", "deliveries", "purchase_orders", "stock_counts",
                "reservations", "orders", "order_items"]


class KitchenDB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        for table, cols in _MIGRATIONS.items():
            have = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for col, kind in cols.items():
                if col not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
        self.conn.commit()

    def reset(self) -> None:
        self.conn.executescript("".join(f"DELETE FROM {t};" for t in _DATA_TABLES))
        self.conn.commit()

    # -- sales -----------------------------------------------------------

    def add_sales(self, rows: list[tuple[date, str, int]]) -> None:
        self.conn.executemany(
            "INSERT OR REPLACE INTO sales (day, dish, plates) VALUES (?, ?, ?)",
            [(d.isoformat(), dish, int(n)) for d, dish, n in rows],
        )
        self.conn.commit()

    def add_hourly(self, rows: list[tuple[date, int, str, int]]) -> None:
        self.conn.executemany(
            "INSERT OR REPLACE INTO sales_hourly (day, hour, dish, plates) VALUES (?, ?, ?, ?)",
            [(d.isoformat(), int(h), dish, int(n)) for d, h, dish, n in rows],
        )
        self.conn.commit()

    def add_live_sale(self, day: date, hour: int, dish: str, delta: int) -> None:
        """An order from the order screen: counts as a sale straight away (negative to undo)."""
        for table, keys, vals in (("sales", "day, dish", (day.isoformat(), dish, delta)),
                                  ("sales_hourly", "day, hour, dish", (day.isoformat(), hour, dish, delta))):
            marks = ", ".join("?" * len(vals))
            self.conn.execute(
                f"INSERT INTO {table} ({keys}, plates) VALUES ({marks}) "
                f"ON CONFLICT ({keys}) DO UPDATE SET plates = MAX(0, plates + excluded.plates)", vals)
        self.conn.commit()

    def import_pos_csv(self, text: str) -> int:
        """Import a POS sales export: date, day, then one column of plates per dish."""
        reader = csv.DictReader(io.StringIO(text))
        rows = []
        for rec in reader:
            day = date.fromisoformat(rec["date"].strip())
            for dish in catalog.DISHES:
                if rec.get(dish, "").strip():
                    rows.append((day, dish, int(float(rec[dish]))))
        self.add_sales(rows)
        return len(rows)

    def sales_on(self, day: date) -> dict[str, int]:
        cur = self.conn.execute("SELECT dish, plates FROM sales WHERE day = ?", (day.isoformat(),))
        return {r["dish"]: r["plates"] for r in cur}

    def sales_between(self, start: date, end: date) -> dict[date, dict[str, int]]:
        cur = self.conn.execute(
            "SELECT day, dish, plates FROM sales WHERE day BETWEEN ? AND ? ORDER BY day",
            (start.isoformat(), end.isoformat()),
        )
        out: dict[date, dict[str, int]] = {}
        for r in cur:
            out.setdefault(date.fromisoformat(r["day"]), {})[r["dish"]] = r["plates"]
        return out

    def hourly_between(self, start: date, end: date) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT day, hour, dish, plates FROM sales_hourly WHERE day BETWEEN ? AND ? ORDER BY day, hour",
            (start.isoformat(), end.isoformat())))

    def last_sales_day(self) -> date | None:
        row = self.conn.execute("SELECT MAX(day) AS d FROM sales").fetchone()
        return date.fromisoformat(row["d"]) if row and row["d"] else None

    # -- supplier bills ----------------------------------------------------

    def add_deliveries(self, rows: list[tuple]) -> None:
        """Rows: (day, supplier, ingredient, billed_qty, price[, received_qty, arrived])."""
        full = [(r[0].isoformat(), r[1], r[2], r[3], r[4],
                 r[5] if len(r) > 5 else r[3], r[6] if len(r) > 6 else None) for r in rows]
        self.conn.executemany(
            "INSERT OR REPLACE INTO deliveries (day, supplier, ingredient, billed_qty, price, received_qty, arrived) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", full)
        self.conn.commit()

    def deliveries_between(self, start: date, end: date, ingredient: str | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM deliveries WHERE day BETWEEN ? AND ?"
        args: list = [start.isoformat(), end.isoformat()]
        if ingredient:
            sql += " AND ingredient = ?"
            args.append(ingredient)
        return list(self.conn.execute(sql + " ORDER BY day", args))

    def latest_price(self, supplier: str, ingredient: str, as_of: date) -> float:
        """The newest rate this supplier charged for this item: from deliveries or from a saved bill.

        Saved bills count too. Before, only deliveries did, so after one bill at a new rate every
        later bill at that same rate was remembered as another price rise."""
        row = self.conn.execute(
            "SELECT price, day FROM deliveries WHERE supplier = ? AND ingredient = ? AND day <= ? ORDER BY day DESC LIMIT 1",
            (supplier, ingredient, as_of.isoformat()),
        ).fetchone()
        bill = self.conn.execute(
            "SELECT s.unit_price AS price, b.day AS day FROM bill_scans s JOIN bills b ON b.id = s.bill_id "
            "WHERE b.supplier = ? AND s.ingredient = ? AND s.unit = ? AND s.unit_price > 0 AND b.day <= ? "
            "ORDER BY b.day DESC, b.id DESC LIMIT 1",
            (supplier, ingredient, catalog.INGREDIENTS[ingredient]["unit"], as_of.isoformat()),
        ).fetchone()
        if bill and (not row or bill["day"] >= row["day"]):  # same day: the bill is what was really charged
            return float(bill["price"])
        if row:
            return float(row["price"])
        return float(catalog.SUPPLIERS[supplier]["prices"][ingredient])

    # -- purchase orders (what was ordered for a day, and how it arrived) ---

    def add_purchase_orders(self, day: date, lines: list[dict]) -> None:
        self.conn.executemany(
            "INSERT OR REPLACE INTO purchase_orders (day, supplier, ingredient, qty, price) VALUES (?, ?, ?, ?, ?)",
            [(day.isoformat(), l["supplier"], l["ingredient"], l["qty"], l["price"]) for l in lines])
        self.conn.commit()

    def purchase_orders(self, day: date) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM purchase_orders WHERE day = ? ORDER BY supplier, ingredient", (day.isoformat(),)))

    def purchase_order(self, po_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM purchase_orders WHERE id = ?", (po_id,)).fetchone()

    def receive_purchase(self, po_id: int, billed: float, received: float, arrived: str,
                         quality: str, note: str, by: str) -> None:
        po = self.purchase_order(po_id)
        self.conn.execute(
            "UPDATE purchase_orders SET status='received', billed_qty=?, received_qty=?, arrived=?, quality=?, "
            "note=?, received_by=? WHERE id=?", (billed, received, arrived, quality, note, by, po_id))
        self.conn.execute(
            "INSERT OR REPLACE INTO deliveries (day, supplier, ingredient, billed_qty, price, received_qty, arrived) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (po["day"], po["supplier"], po["ingredient"], billed, po["price"], received, arrived))
        self.conn.commit()

    # -- stock counts --------------------------------------------------------

    def set_stock_count(self, day: date, counts: dict[str, float], by: str) -> None:
        self.conn.executemany(
            "INSERT OR REPLACE INTO stock_counts (day, ingredient, qty, counted_by) VALUES (?, ?, ?, ?)",
            [(day.isoformat(), ing, float(q), by) for ing, q in counts.items()])
        self.conn.commit()

    def stock_count(self, day: date) -> dict[str, float]:
        cur = self.conn.execute("SELECT ingredient, qty FROM stock_counts WHERE day = ?", (day.isoformat(),))
        return {r["ingredient"]: r["qty"] for r in cur}

    # -- reservations ----------------------------------------------------------

    def add_reservation(self, r: dict) -> int:
        cur = self.conn.execute(
            "INSERT INTO reservations (day, time, name, phone, party, table_no, status, notes, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (r["day"], r["time"], r["name"], r.get("phone") or "", int(r["party"]), r.get("table_no") or "",
             r.get("status", "booked"), r.get("notes") or "", r.get("created_by") or ""))
        self.conn.commit()
        return cur.lastrowid

    def reservations(self, start: date, end: date) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM reservations WHERE day BETWEEN ? AND ? ORDER BY day, time",
            (start.isoformat(), end.isoformat())))

    def set_reservation_status(self, rid: int, status: str) -> bool:
        cur = self.conn.execute("UPDATE reservations SET status = ? WHERE id = ?", (status, rid))
        self.conn.commit()
        return cur.rowcount > 0

    # -- customer orders ---------------------------------------------------------

    def add_order(self, day: date, time: str, channel: str, table_no: str, items: dict[str, int],
                  note: str, by: str, status: str = "new") -> int:
        cur = self.conn.execute(
            "INSERT INTO orders (day, time, channel, table_no, status, note, created_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (day.isoformat(), time, channel, table_no, status, note, by))
        oid = cur.lastrowid
        self.conn.executemany("INSERT INTO order_items (order_id, dish, qty) VALUES (?, ?, ?)",
                              [(oid, d, int(q)) for d, q in items.items() if int(q) > 0])
        self.conn.commit()
        return oid

    def orders(self, day: date) -> list[dict]:
        rows = list(self.conn.execute("SELECT * FROM orders WHERE day = ? ORDER BY id DESC", (day.isoformat(),)))
        items: dict[int, dict[str, int]] = {}
        for r in self.conn.execute(
                "SELECT oi.order_id, oi.dish, oi.qty FROM order_items oi JOIN orders o ON o.id = oi.order_id "
                "WHERE o.day = ?", (day.isoformat(),)):
            items.setdefault(r["order_id"], {})[r["dish"]] = r["qty"]
        return [{**dict(r), "items": items.get(r["id"], {})} for r in rows]

    def order(self, oid: int) -> dict | None:
        r = self.conn.execute("SELECT * FROM orders WHERE id = ?", (oid,)).fetchone()
        if not r:
            return None
        items = {i["dish"]: i["qty"] for i in self.conn.execute(
            "SELECT dish, qty FROM order_items WHERE order_id = ?", (oid,))}
        return {**dict(r), "items": items}

    def set_order_status(self, oid: int, status: str) -> None:
        self.conn.execute("UPDATE orders SET status = ? WHERE id = ?", (status, oid))
        self.conn.commit()

    # -- bill scans (expiry tracking; owner + stores) ---------------------------

    def add_bill_scans(self, rows: list[dict], bill_id: int | None = None) -> int:
        self.conn.executemany(
            "INSERT INTO bill_scans (day, time, supplier, ingredient, item_name, qty, unit, unit_price, amount, "
            "expiry, expiry_source, created_by, bill_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(r["day"], r["time"], r.get("supplier"), r["ingredient"], r["item_name"], r.get("qty"), r.get("unit"),
              r.get("unit_price"), r.get("amount"), r.get("expiry"), r.get("expiry_source"), r.get("created_by"),
              bill_id)
             for r in rows])
        self.conn.commit()
        return len(rows)

    def bill_scans(self, limit: int = 200) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM bill_scans ORDER BY id DESC LIMIT ?", (limit,)))

    def add_bill(self, b: dict) -> int:
        """Save one checked bill (see bills.settle) and its expiry rows; returns the bill's id."""
        cur = self.conn.execute(
            "INSERT INTO bills (day, time, store, store_key, supplier, bill_no, bill_date, lines_total, tax, discount, "
            "total, total_source, check_ok, check_text, payment, read_by, lines, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (b["day"], b["time"], b.get("store"), b.get("store_key"), b.get("supplier_code"), b.get("bill_no"),
             b.get("bill_date"), b.get("lines_total"), b.get("tax"), b.get("discount"), b.get("total"),
             b.get("total_source"), int(bool(b["check"]["ok"])), b["check"]["text"], b.get("payment"),
             b.get("how"), json.dumps(b["lines"], ensure_ascii=False), b.get("created_by")))
        bill_id = int(cur.lastrowid)
        self.add_bill_scans(b.get("rows") or [], bill_id)  # commits
        return bill_id

    def bills(self, limit: int = 100) -> list[dict]:
        out = []
        for r in self.conn.execute("SELECT * FROM bills ORDER BY id DESC LIMIT ?", (limit,)):
            d = dict(r)
            d["lines"] = json.loads(d["lines"] or "[]")
            d["check_ok"] = bool(d["check_ok"])
            out.append(d)
        return out

    def find_bill(self, store_key: str, bill_no: str | None, bill_date: str | None,
                  total: float | None) -> dict | None:
        """An earlier scan of the same bill: same store and bill number, or (no number) same date and total."""
        if bill_no:
            row = self.conn.execute(
                "SELECT id, day, time, total FROM bills WHERE store_key = ? AND lower(bill_no) = lower(?) "
                "ORDER BY id DESC LIMIT 1", (store_key, bill_no)).fetchone()
        elif bill_date and total:
            row = self.conn.execute(
                "SELECT id, day, time, total FROM bills WHERE store_key = ? AND bill_date = ? AND abs(total - ?) < 0.5 "
                "ORDER BY id DESC LIMIT 1", (store_key, bill_date, total)).fetchone()
        else:
            row = None
        return dict(row) if row else None

    # -- export ------------------------------------------------------------------

    def export_pos_csv(self, path: Path) -> None:
        cur = self.conn.execute("SELECT DISTINCT day FROM sales WHERE day <= ? ORDER BY day",
                                (catalog.HISTORY_END.isoformat(),))
        days = [date.fromisoformat(r["day"]) for r in cur]
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["date", "day", *catalog.DISHES.keys()])
            for d in days:
                s = self.sales_on(d)
                w.writerow([d.isoformat(), catalog.WEEKDAYS[d.weekday()], *(s.get(k, 0) for k in catalog.DISHES)])


def dish_revenue(plates: dict[str, int]) -> int:
    return sum(catalog.DISHES[d]["price"] * n for d, n in plates.items())
