import datetime
import os

from dotenv import load_dotenv
from telethon import TelegramClient, events

load_dotenv()

api_id = int(os.getenv("API_ID"))
api_hash = os.getenv("API_HASH")
target_user_ids = os.getenv("TARGET_USER_ID").split(",")

client = TelegramClient("session_name", api_id, api_hash)


@client.on(events.UserUpdate)
async def handler(event):
    if not str(event.user_id) in target_user_ids:
        return

    if event.online is not None:
        user = await event.get_user()
        if user is None:
            try:
                user = await client.get_entity(event.user_id)
            except Exception:
                user = None

        name = user.first_name if user else "Target User"
        state = "ONLINE" if event.online else "OFFLINE"
        date_time = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{date_time}]: {name} ({event.user_id}) is now {state}.")


async def main():
    await client.start()
    await client.get_dialogs()
    print(f"Listening for status changes for user(s) {target_user_ids}...")
    await client.run_until_disconnected()


client.loop.run_until_complete(main())
