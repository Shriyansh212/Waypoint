"""Check the weather for every trip that starts within the forecast window (or is under way).

The API runs this itself once a day while it is awake (WEATHER_JOB_INTERVAL_HOURS, 0 = off). A free
host that sleeps may miss it, so this script does the same once, for an external scheduler (a
Render cron job, a GitHub Action, cron):
    uv run python -m scripts.weather_job

It only stores proposals on the trips; nothing is applied. The traveller sees the banner next time
the trip is opened.
"""

import asyncio
import logging

from app.chat.services import default_services
from app.config import get_settings
from app.services.trip_editor import default_editor
from app.services.weather import build_watcher
from app.store.mongo import create_client


async def main() -> int:
    settings = get_settings()
    client = create_client(settings)
    try:
        db = client[settings.mongo_db]
        chat = default_services(settings, db)
        watcher = build_watcher(db, settings, default_editor(db, settings), chat)
        return await watcher.run_daily()
    finally:
        await client.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(f"checked {asyncio.run(main())} trip(s)")
