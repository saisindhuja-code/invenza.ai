"""Load the demo history into the database and memory.

    python -m invenza.seed           # wipe and reload everything
    python -m invenza.seed --check   # show what memory holds, without changing it
"""

from __future__ import annotations

import argparse
import asyncio

from . import catalog
from .config import load_settings
from .service import KitchenService


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only report what is stored")
    args = parser.parse_args()

    svc = KitchenService(load_settings())
    await svc.startup()
    print(f"Memory backend: {svc.memory.status()['detail']}")
    if not args.check:
        await svc.seed(reset=True)
    events = await svc.events(catalog.HISTORY_WEEKS)
    print(f"Memory holds {len(events)} kitchen events. Sales days in the database: up to {svc.db.last_sales_day()}.")
    lessons = await svc.lessons(catalog.HISTORY_WEEKS)
    for item in lessons["lessons"][:5]:
        print(" -", item["text"])


if __name__ == "__main__":
    asyncio.run(main())
