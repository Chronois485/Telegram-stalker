import logging
import os
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv
from telethon import TelegramClient, events

load_dotenv()

api_id = int(os.getenv("API_ID"))
api_hash = os.getenv("API_HASH")
target_user_ids = {
    uid.strip() for uid in os.getenv("TARGET_USER_ID", "").split(",") if uid.strip()
}

LOG_FILE = os.getenv("LOG_FILE", "status_tracker.log")

logger = logging.getLogger("telegram_tracker")
logger.setLevel(logging.INFO)
logger.propagate = False

formatter = logging.Formatter(
    "[%(asctime)s] [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

console_handler = logging.StreamHandler()
console_handler.setFormatter(formatter)

file_handler = RotatingFileHandler(
    LOG_FILE,
    maxBytes=5 * 1024 * 1024,
    backupCount=3,
    encoding="utf-8",
)
file_handler.setFormatter(formatter)

logger.addHandler(console_handler)
logger.addHandler(file_handler)

logging.getLogger("telethon").setLevel(logging.WARNING)

client = TelegramClient("session_name", api_id, api_hash)


@client.on(events.UserUpdate)
async def handler(event):
    if str(event.user_id) not in target_user_ids:
        return

    if event.online is not None:
        user = await event.get_user()
        if user is None:
            try:
                user = await client.get_entity(event.user_id)
            except Exception as exc:
                logger.warning(
                    "Failed to fetch user entity for %s: %s",
                    event.user_id,
                    exc,
                )
                user = None

        name = user.first_name if user and user.first_name else "Target User"
        state = "ONLINE" if event.online else "OFFLINE"
        logger.info("%s (%s) is now %s.", name, event.user_id, state)


async def main():
    await client.start()
    await client.get_dialogs()
    logger.info(
        "Listening for status changes for user(s) %s... (log file: %s)",
        sorted(target_user_ids),
        LOG_FILE,
    )
    try:
        await client.run_until_disconnected()
    except Exception:
        logger.exception("Critical error while running the client")
        raise


if __name__ == "__main__":
    try:
        client.loop.run_until_complete(main())
    except KeyboardInterrupt:
        logger.info("Stopped by user.")
