"""Logins and roles.

Three kinds of people use Invenza.ai:

- owner:  the owner/CEO. Sees everything: money, suppliers, memory, the team.
- chef:   the kitchen. Sees quantities, prep, orders, rush hours. No money.
- worker: purchase & stores (gets the vegetables, chicken, dairy). Sees what to buy and
          receive, supplier rates and low stock. No sales or profit.

Passwords are stored as scrypt hashes. A login is a signed cookie (username, expiry and a
fingerprint of the password hash, signed with HMAC-SHA256), so any copy of the server can check
it without a shared database: on Vercel each request may reach a different copy. Changing a
password or switching a user off ends their logins; logging out lists that cookie as signed out.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from datetime import datetime

from .db import KitchenDB

ROLES = {
    "owner": {"label": "Owner / Admin", "home": "overview"},
    "chef": {"label": "Kitchen / Chef", "home": "kitchen"},
    "worker": {"label": "Purchase & Stores", "home": "deliveries"},
}

# What each role may do. The server checks these on every request; the page only hides buttons.
PERMISSIONS: dict[str, set[str]] = {
    "owner": {"money", "plan", "brief", "memory", "replay", "suppliers", "ideas", "team", "stock", "usage",
              "sales", "rush", "prep", "orders.take", "orders.kitchen", "reservations.edit",
              "reservations.view", "deliveries", "buy", "bills", "notes", "chat", "demo"},
    "chef": {"stock", "usage", "sales", "rush", "prep", "orders.kitchen", "reservations.view", "notes", "chat"},
    "worker": {"stock.low", "deliveries", "buy", "prices", "bills", "notes", "chat"},
}

SESSION_HOURS = 12
_MAX_FAILS = 5
_LOCK_SECONDS = 60


def can(role: str, perm: str) -> bool:
    perms = PERMISSIONS.get(role, set())
    return perm in perms or (perm == "prices" and "money" in perms) or (perm == "stock.low" and "stock" in perms)


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def secret_for(settings) -> bytes:
    """The key that signs login cookies. Every copy of the server must use the same one."""
    if settings.session_secret:
        return settings.session_secret.encode("utf-8")
    keys = "|".join(k or "" for k in (settings.hindsight_api_key, settings.groq_api_key))
    if keys.strip("|"):
        # No INVENZA_SECRET: derive one from the API keys, which every copy already has.
        return hmac.new(keys.encode("utf-8"), b"invenza-login-v1", hashlib.sha256).digest()
    path = settings.data_dir / "login_secret"     # offline mode: a random key kept with the data
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(secrets.token_bytes(32))
    return path.read_bytes()


class Auth:
    def __init__(self, db: KitchenDB, secret: bytes):
        self.db = db
        self._secret = secret
        self._fails: dict[str, list[float]] = {}
        # (username, password) -> fingerprint it was checked against, and the answer. Lets the login
        # page ask "does the demo password still work?" without hashing on every visit.
        self._demo_ok: dict[tuple[str, str], tuple[str, bool]] = {}

    # -- users -----------------------------------------------------------------

    def create_user(self, username: str, name: str, role: str, password: str, salt: bytes | None = None) -> None:
        username = username.strip().lower()
        if role not in ROLES:
            raise ValueError("Unknown role")
        if not username.isascii() or not username.replace(".", "").replace("_", "").isalnum():
            raise ValueError("Username: letters, numbers, dots and underscores only")
        if len(password) < 8:
            raise ValueError("Password must be at least 8 characters")
        if self.user(username):
            raise ValueError("That username is taken")
        salt = salt or secrets.token_bytes(16)
        self.db.conn.execute(
            "INSERT INTO users (username, name, role, salt, pw_hash, active, created) VALUES (?, ?, ?, ?, ?, 1, ?)",
            (username, name.strip() or username, role, salt, _hash(password, salt), datetime.now().isoformat()))
        self.db.conn.commit()

    def user(self, username: str) -> dict | None:
        r = self.db.conn.execute("SELECT username, name, role, active FROM users WHERE username = ?",
                                 (username.strip().lower(),)).fetchone()
        return dict(r) if r else None

    def users(self) -> list[dict]:
        return [dict(r) for r in self.db.conn.execute(
            "SELECT username, name, role, active, created FROM users ORDER BY role, username")]

    def set_password(self, username: str, password: str) -> None:
        if len(password) < 8:
            raise ValueError("Password must be at least 8 characters")
        salt = secrets.token_bytes(16)
        # The new hash changes the fingerprint inside login cookies, so old logins stop working.
        # Usernames are stored in lower case: "MANJU" used to answer "ok" and change nothing.
        cur = self.db.conn.execute("UPDATE users SET salt = ?, pw_hash = ? WHERE username = ?",
                                   (salt, _hash(password, salt), username.strip().lower()))
        self.db.conn.commit()
        if not cur.rowcount:
            raise LookupError("No such user")

    def set_active(self, username: str, active: bool) -> None:
        cur = self.db.conn.execute("UPDATE users SET active = ? WHERE username = ?",
                                   (1 if active else 0, username.strip().lower()))
        self.db.conn.commit()
        if not cur.rowcount:
            raise LookupError("No such user")

    def count(self) -> int:
        return self.db.conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]

    # -- login -------------------------------------------------------------------

    def locked(self, username: str) -> bool:
        now = time.time()
        recent = [t for t in self._fails.get(username, []) if now - t < _LOCK_SECONDS]
        if recent:
            self._fails[username] = recent
        else:
            self._fails.pop(username, None)
        return len(recent) >= _MAX_FAILS

    def _note_fail(self, username: str) -> None:
        now = time.time()
        if len(self._fails) > 1000:  # random usernames used to grow this dict forever
            self._fails = {u: ts for u, ts in self._fails.items() if ts and now - ts[-1] < _LOCK_SECONDS}
        self._fails.setdefault(username, []).append(now)

    def password_works(self, username: str, password: str) -> bool:
        """Whether this password would log in, WITHOUT counting a miss as a failed login.

        For the login page's demo buttons only. It used to call check_password, so once the owner
        changed the demo password, every visit to the login page counted as a wrong try and after
        5 visits the owner was locked out with their correct password."""
        username = username.strip().lower()
        r = self.db.conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if not r or not r["active"]:
            return False
        fp = self._fingerprint(r)
        cached = self._demo_ok.get((username, password))
        if cached and cached[0] == fp:
            return cached[1]
        ok = hmac.compare_digest(_hash(password, bytes(r["salt"])), r["pw_hash"])
        self._demo_ok[(username, password)] = (fp, ok)
        return ok

    def check_password(self, username: str, password: str) -> dict | None:
        username = username.strip().lower()
        if self.locked(username):
            return None
        r = self.db.conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        # Hash even when the user doesn't exist, so timing doesn't reveal valid usernames.
        salt = r["salt"] if r else b"0" * 16
        ok = hmac.compare_digest(_hash(password, salt), r["pw_hash"] if r else b"")
        if not (r and ok and r["active"]):
            self._note_fail(username)
            return None
        self._fails.pop(username, None)
        return {"username": r["username"], "name": r["name"], "role": r["role"]}

    @staticmethod
    def _fingerprint(row) -> str:
        return hashlib.sha256(bytes(row["salt"]) + bytes(row["pw_hash"])).hexdigest()[:16]

    def _sign(self, payload: bytes) -> bytes:
        return hmac.new(self._secret, payload, hashlib.sha256).digest()

    def start_session(self, username: str) -> str:
        username = username.strip().lower()
        r = self.db.conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        expires = int(time.time()) + SESSION_HOURS * 3600
        # The random part makes every login a new token. Without it, logging out and straight back in
        # within the same second gave the same token, which was already signed out.
        payload = f"{username}|{expires}|{self._fingerprint(r)}|{secrets.token_hex(8)}".encode("utf-8")
        return f"{_b64(payload)}.{_b64(self._sign(payload))}"

    def _read(self, token: str | None) -> tuple[dict, int] | None:
        """The user and expiry inside a valid, unexpired, not signed-out login cookie."""
        if not token:
            return None
        try:
            p64, s64 = token.split(".")
            payload = _unb64(p64)
            parts = payload.decode("utf-8").split("|")
            if len(parts) not in (3, 4):  # 3: a login from before the random part was added
                return None
            username, expires, fp = parts[:3]
            expires_at = int(expires)
            sig = _unb64(s64)
        except (ValueError, UnicodeDecodeError):   # also covers bad base64 (binascii.Error)
            return None
        if not hmac.compare_digest(sig, self._sign(payload)) or expires_at < time.time():
            return None
        if self.db.conn.execute("SELECT 1 FROM signed_out WHERE token_hash = ?", (_token_hash(token),)).fetchone():
            return None
        r = self.db.conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if not r or not r["active"] or not hmac.compare_digest(fp, self._fingerprint(r)):
            return None
        return {"username": r["username"], "name": r["name"], "role": r["role"]}, expires_at

    def session_user(self, token: str | None) -> dict | None:
        found = self._read(token)
        return found[0] if found else None

    def end_session(self, token: str | None) -> None:
        found = self._read(token)
        if not found:
            return
        now = int(time.time())
        self.db.conn.execute("DELETE FROM signed_out WHERE expires < ?", (now,))
        self.db.conn.execute("INSERT OR IGNORE INTO signed_out (token_hash, expires) VALUES (?, ?)",
                             (_token_hash(token), found[1]))
        self.db.conn.commit()

    def ensure_demo_users(self, accounts: list[dict]) -> None:
        """First start only: create the demo logins listed in catalog.DEMO_ACCOUNTS."""
        if self.count():
            return
        for a in accounts:
            # A salt derived from the signing key: every server copy makes the same hash for a demo
            # account, so a login made on one copy is accepted by the others. (These passwords are
            # public demo ones; accounts made on the Team page get a random salt.)
            salt = hmac.new(self._secret, f"demo-salt|{a['username']}".encode("utf-8"), hashlib.sha256).digest()[:16]
            self.create_user(a["username"], a["name"], a["role"], a["password"], salt=salt)


def describe(user: dict) -> dict:
    role = user["role"]
    return {**user, "role_label": ROLES[role]["label"], "home": ROLES[role]["home"],
            "permissions": sorted(PERMISSIONS[role])}
