"""Settings, read from environment variables (or a .env file)."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


@dataclass
class Settings:
    data_dir: Path
    hindsight_api_key: str | None
    hindsight_base_url: str
    hindsight_bank_id: str
    hindsight_self_hosted: bool
    groq_api_key: str | None
    groq_model: str
    groq_base_url: str
    clock: str = "19:00"          # time of day in the demo restaurant; "live" uses the real clock
    demo_logins: bool = True       # show one-click demo accounts on the login page
    secure_cookies: bool = False   # set True when served over https
    session_secret: str | None = None  # signs login cookies; every server copy must share it
    groq_vision_model: str | None = None  # reads bill photos; None means use groq_model


def load_settings() -> Settings:
    base_url = os.getenv("HINDSIGHT_BASE_URL", "https://api.hindsight.vectorize.io")
    # On Vercel the app's own folder is read-only and https is always on.
    on_vercel = bool(os.getenv("VERCEL"))
    default_data = Path(tempfile.gettempdir()) / "invenza" if on_vercel else ROOT / "data"
    secure = os.getenv("INVENZA_SECURE_COOKIES", "")
    return Settings(
        data_dir=Path(os.getenv("INVENZA_DATA_DIR") or default_data),
        hindsight_api_key=os.getenv("HINDSIGHT_API_KEY") or None,
        hindsight_base_url=base_url,
        hindsight_bank_id=os.getenv("HINDSIGHT_BANK_ID", "invenza-ravis-biryani-house"),
        # A self-hosted Hindsight (e.g. http://localhost:8888) needs no key.
        hindsight_self_hosted=os.getenv("HINDSIGHT_SELF_HOSTED", "").lower() in {"1", "true", "yes"},
        groq_api_key=os.getenv("GROQ_API_KEY") or None,
        groq_model=os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b"),
        groq_base_url=os.getenv("GROQ_BASE_URL", "https://api.groq.com"),
        # 19:00 as the README says: lunch is sold, the dairy delivery is due, dinner is ahead. ("live"
        # used to be the default here, so the app, and the test suite, changed with the time of day.)
        clock=os.getenv("INVENZA_CLOCK", "19:00").strip() or "19:00",
        demo_logins=os.getenv("INVENZA_DEMO_LOGINS", "1").lower() not in {"0", "false", "no"},
        secure_cookies=secure.lower() in {"1", "true", "yes"} if secure else on_vercel,
        session_secret=os.getenv("INVENZA_SECRET") or None,
        groq_vision_model=os.getenv("GROQ_VISION_MODEL") or None,
    )
