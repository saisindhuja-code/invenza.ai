import asyncio
import os
import tempfile
from pathlib import Path

import pytest

# Tests never touch real services. Set the keys to empty rather than removing them: the app loads
# .env when it is imported and python-dotenv never overrides a variable that is already set, so a
# removed key came straight back from .env (and a demo reset in a test could wipe the real memory bank).
for key in ("HINDSIGHT_API_KEY", "GROQ_API_KEY", "HINDSIGHT_SELF_HOSTED", "INVENZA_SECRET"):
    os.environ[key] = ""
os.environ["INVENZA_CLOCK"] = "19:00"

from invenza.config import Settings  # noqa: E402
from invenza.generator import generate  # noqa: E402
from invenza.llm import LLM  # noqa: E402
from invenza.service import KitchenService  # noqa: E402


def make_settings(tmp: Path) -> Settings:
    return Settings(data_dir=tmp, hindsight_api_key=None, hindsight_base_url="http://unused",
                    hindsight_bank_id="test", hindsight_self_hosted=False, groq_api_key=None,
                    groq_model="x", groq_base_url="http://unused")


@pytest.fixture(scope="session")
def history():
    return generate()


@pytest.fixture()
def svc(tmp_path):
    s = KitchenService(make_settings(tmp_path))
    asyncio.run(s.seed(reset=True, log=lambda *_: None))
    return s


def run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def tmpdir_path():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


__all__ = ["run", "make_settings", "LLM"]
