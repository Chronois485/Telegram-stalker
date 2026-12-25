import asyncio
import logging
import os
import queue
import signal
from logging.handlers import RotatingFileHandler
from typing import Optional
from zoneinfo import ZoneInfo

import flet as ft
from dotenv import load_dotenv
from telethon import TelegramClient, events

load_dotenv()

KYIV_TZ = ZoneInfo("Europe/Kyiv")

DEFAULT_LOG_FILE = os.getenv("LOG_FILE", "status_tracker.log")
SESSION_NAME = os.getenv("SESSION_NAME", "session_name")
MAX_UI_USERS = 250
MAX_UI_LOGS = 500

formatter = logging.Formatter(
    "[%(asctime)s] [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

logger = logging.getLogger("telegram_tracker")
logger.setLevel(logging.INFO)
logger.propagate = False

console_handler = logging.StreamHandler()
console_handler.setFormatter(formatter)

file_handler = RotatingFileHandler(
    DEFAULT_LOG_FILE,
    maxBytes=5 * 1024 * 1024,
    backupCount=3,
    encoding="utf-8",
)
file_handler.setFormatter(formatter)

logger.addHandler(console_handler)
logger.addHandler(file_handler)

logging.getLogger("telethon").setLevel(logging.WARNING)


def is_gui_disabled() -> bool:
    return os.getenv("DISABLE_GUI", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


class QueueLogHandler(logging.Handler):
    def __init__(self, log_queue: queue.Queue):
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.log_queue.put_nowait(self.format(record))
        except Exception:
            pass


def parse_target_ids(raw: str) -> set[str]:
    return {uid.strip() for uid in raw.split(",") if uid.strip()}


def is_target_user(user_id: int | str, raw_targets: str) -> bool:
    targets = parse_target_ids(raw_targets)
    return "*" in targets or str(user_id) in targets


def format_last_online(user) -> Optional[str]:
    status = getattr(user, "status", None) if user is not None else None
    was_online = getattr(status, "was_online", None)
    if was_online is None:
        return None
    return was_online.astimezone(KYIV_TZ).strftime("%Y-%m-%d %H:%M:%S %Z")


def attach_user_update_handler(
    client: TelegramClient,
    raw_targets: str,
    on_status_update=None,
) -> None:
    @client.on(events.UserUpdate)
    async def handler(event):
        uid_str = str(event.user_id)
        if not is_target_user(uid_str, raw_targets):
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
            last_online = format_last_online(user)
            state = "ONLINE" if event.online else "OFFLINE"

            if state == "ONLINE":
                logger.info("%s (%s) is now ONLINE.", name, event.user_id)
            else:
                logger.info(
                    "%s (%s) is now OFFLINE (last online: %s).",
                    name,
                    event.user_id,
                    last_online or "unknown",
                )

            if on_status_update is not None:
                on_status_update(uid_str, name, state, last_online or "unknown")


async def run_cli_tracker() -> None:
    raw_api_id = os.getenv("API_ID", "").strip()
    api_hash = os.getenv("API_HASH", "").strip()
    raw_targets = os.getenv("TARGET_USER_ID", "").strip()

    try:
        api_id = int(raw_api_id)
    except ValueError:
        logger.error("API_ID must be a valid integer in .env for CLI mode.")
        return

    if not api_hash:
        logger.error("API_HASH is required in .env for CLI mode.")
        return

    client = TelegramClient(SESSION_NAME, api_id, api_hash)
    attach_user_update_handler(client, raw_targets)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_stop() -> None:
        logger.info("Shutdown signal received; stopping tracker...")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop)
        except NotImplementedError:
            pass

    try:
        await client.start()
        await client.get_dialogs()

        targets = parse_target_ids(raw_targets)
        watch_all = "*" in targets
        display_targets = ["* (all users)"] if watch_all else sorted(targets)
        logger.info(
            "CLI mode listening for status changes for user(s) %s... (log file: %s)",
            display_targets,
            DEFAULT_LOG_FILE,
        )

        disconnect_task = asyncio.create_task(client.run_until_disconnected())
        stop_task = asyncio.create_task(stop_event.wait())
        done, pending = await asyncio.wait(
            {disconnect_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    except KeyboardInterrupt:
        logger.info("Stopped by keyboard interrupt.")
    except Exception:
        logger.exception("Critical error while running the CLI client")
    finally:
        if client.is_connected():
            await client.disconnect()
        logger.info("Disconnected.")


async def main(page: ft.Page) -> None:
    page.title = "Telegram Status Tracker"
    page.window.width = 760
    page.window.height = 620
    page.theme_mode = ft.ThemeMode.DARK

    log_queue: queue.Queue[str] = queue.Queue()
    ui_log_handler = QueueLogHandler(log_queue)
    ui_log_handler.setFormatter(formatter)
    logger.addHandler(ui_log_handler)

    client: Optional[TelegramClient] = None
    tracker_task: Optional[asyncio.Task] = None
    session_lock = asyncio.Lock()
    stop_requested = False

    api_id_field = ft.TextField(
        label="API_ID",
        value=os.getenv("API_ID", ""),
        width=180,
        dense=True,
    )
    api_hash_field = ft.TextField(
        label="API_HASH",
        value=os.getenv("API_HASH", ""),
        password=True,
        can_reveal_password=True,
        expand=True,
        dense=True,
    )
    targets_field = ft.TextField(
        label="TARGET_USER_ID (comma-separated, * for all)",
        value=os.getenv("TARGET_USER_ID", ""),
        expand=True,
        dense=True,
    )
    log_file_text = ft.Text(
        f"Log file: {DEFAULT_LOG_FILE}",
        size=12,
        color=ft.Colors.GREY_400,
    )

    status_label = ft.Text("DISCONNECTED")
    status_icon = ft.Icon(ft.Icons.CIRCLE, size=12, color=ft.Colors.GREY_500)
    status_chip = ft.Chip(label=status_label, leading=status_icon)

    user_statuses_column = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, height=450)
    user_status_tiles: dict[str, tuple[ft.Icon, ft.Text, ft.Text]] = {}

    log_list = ft.ListView(expand=True, spacing=2, auto_scroll=True)
    log_box = ft.Container(
        content=log_list,
        height=240,
        border=ft.Border.all(1, ft.Colors.WHITE_24),
        border_radius=8,
        padding=8,
    )

    auth_future: Optional[asyncio.Future] = None
    auth_prompt_text = ft.Text("")
    auth_input = ft.TextField(label="Value", autofocus=True)
    auth_dialog = ft.AlertDialog(
        modal=True,
        title=ft.Text("Telegram Authentication"),
        content=ft.Column([auth_prompt_text, auth_input], tight=True, width=340),
        actions=[],
    )

    def set_status(label: str, color: str) -> None:
        status_label.value = label
        status_icon.color = color

    def update_user_status(
        user_id: str, name: str, state: str, last_online: str
    ) -> None:
        is_online = state == "ONLINE"
        icon_color = ft.Colors.GREEN_400 if is_online else ft.Colors.GREY_400
        subtitle = (
            f"ID: {user_id} — {state}"
            f"{f' — Last Online: {last_online}' if state != 'ONLINE' else ''}"
        )

        if user_id not in user_status_tiles:
            if len(user_status_tiles) >= MAX_UI_USERS:
                oldest_id = next(iter(user_status_tiles))
                user_status_tiles.pop(oldest_id, None)
                if user_statuses_column.controls:
                    user_statuses_column.controls.pop(0)

            icon = ft.Icon(ft.Icons.PERSON, color=icon_color)
            title = ft.Text(name, weight=ft.FontWeight.W_600)
            sub = ft.Text(subtitle, size=12)
            user_status_tiles[user_id] = (icon, title, sub)
            user_statuses_column.controls.append(
                ft.ListTile(dense=True, leading=icon, title=title, subtitle=sub)
            )
        else:
            icon, title, sub = user_status_tiles[user_id]
            icon.color = icon_color
            title.value = name
            sub.value = subtitle

    async def prompt_auth(prompt_text: str, is_password: bool = False) -> str:
        nonlocal auth_future
        loop = asyncio.get_running_loop()
        auth_future = loop.create_future()

        auth_prompt_text.value = prompt_text
        auth_input.value = ""
        auth_input.password = is_password

        def close_dialog() -> None:
            auth_dialog.open = False
            page.update()

        def submit(_e=None) -> None:
            if auth_future and not auth_future.done():
                auth_future.set_result(auth_input.value.strip())
            close_dialog()

        def cancel(_e=None) -> None:
            if auth_future and not auth_future.done():
                auth_future.cancel()
            close_dialog()

        auth_input.on_submit = submit
        auth_dialog.actions = [
            ft.TextButton("Cancel", on_click=cancel),
            ft.FilledButton("Submit", on_click=submit),
        ]

        page.show_dialog(auth_dialog)
        page.update()
        return await auth_future

    async def disconnect_client() -> None:
        nonlocal client
        if client is None:
            return
        active = client
        client = None
        try:
            if active.is_connected():
                await active.disconnect()
        except Exception:
            logger.exception("Error while disconnecting Telegram client")

    async def run_tracker() -> None:
        nonlocal client, stop_requested
        stop_requested = False

        async with session_lock:
            try:
                api_id = int(api_id_field.value.strip())
            except ValueError:
                logger.error("API_ID must be a valid integer.")
                set_status("ERROR", ft.Colors.RED_400)
                start_btn.disabled = False
                stop_btn.disabled = True
                page.update()
                return

            api_hash = api_hash_field.value.strip()
            if not api_hash:
                logger.error("API_HASH is required.")
                set_status("ERROR", ft.Colors.RED_400)
                start_btn.disabled = False
                stop_btn.disabled = True
                page.update()
                return

            await disconnect_client()
            local_client = TelegramClient(SESSION_NAME, api_id, api_hash)
            client = local_client

            attach_user_update_handler(
                local_client,
                targets_field.value,
                on_status_update=update_user_status,
            )

            set_status("CONNECTING", ft.Colors.AMBER_400)
            page.update()

            try:
                await local_client.start(
                    phone=lambda: prompt_auth(
                        "Enter your phone number (e.g. +380...):"
                    ),
                    code_callback=lambda: prompt_auth("Enter the Telegram login code:"),
                    password=lambda: prompt_auth(
                        "Enter your 2FA password:", is_password=True
                    ),
                )
                await local_client.get_dialogs()

                raw_targets = parse_target_ids(targets_field.value)
                watch_all = "*" in raw_targets
                display_targets = (
                    ["* (all users)"] if watch_all else sorted(raw_targets)
                )

                for uid in sorted(raw_targets - {"*"}):
                    update_user_status(uid, "Target User", "UNKNOWN", "unknown")

                set_status("LISTENING", ft.Colors.GREEN_400)
                logger.info(
                    "Listening for status changes for user(s) %s... (log file: %s)",
                    display_targets,
                    DEFAULT_LOG_FILE,
                )
                page.update()

                await local_client.run_until_disconnected()
            except asyncio.CancelledError:
                logger.info("Tracker task cancelled.")
            except Exception:
                logger.exception("Critical error while running the client")
                set_status("ERROR", ft.Colors.RED_400)
            finally:
                if client is local_client:
                    await disconnect_client()
                else:
                    try:
                        if local_client.is_connected():
                            await local_client.disconnect()
                    except Exception:
                        pass

                start_btn.disabled = False
                stop_btn.disabled = True
                if not stop_requested and status_label.value != "ERROR":
                    set_status("DISCONNECTED", ft.Colors.GREY_500)
                page.update()

    async def on_start_click(_e) -> None:
        nonlocal tracker_task
        if session_lock.locked() or (tracker_task and not tracker_task.done()):
            return
        start_btn.disabled = True
        stop_btn.disabled = False
        page.update()
        tracker_task = asyncio.create_task(run_tracker())

    async def on_stop_click(_e) -> None:
        nonlocal stop_requested
        stop_requested = True
        stop_btn.disabled = True
        set_status("STOPPING", ft.Colors.AMBER_400)
        logger.info("Stopped by user.")
        page.update()

        await disconnect_client()
        if tracker_task and not tracker_task.done():
            tracker_task.cancel()

    def on_clear_logs(_e) -> None:
        log_list.controls.clear()
        page.update()

    async def drain_logs_loop() -> None:
        while True:
            changed = False
            while not log_queue.empty():
                msg = log_queue.get_nowait()
                log_list.controls.append(
                    ft.Text(msg, font_family="Consolas", size=12, selectable=True)
                )
                if len(log_list.controls) > MAX_UI_LOGS:
                    del log_list.controls[: len(log_list.controls) - MAX_UI_LOGS]
                changed = True
            if changed:
                page.update()
            await asyncio.sleep(0.25)

    start_btn = ft.FilledButton(
        "Start", icon=ft.Icons.PLAY_ARROW, on_click=on_start_click
    )
    stop_btn = ft.OutlinedButton(
        "Stop",
        icon=ft.Icons.STOP,
        disabled=True,
        on_click=on_stop_click,
    )
    clear_btn = ft.TextButton(
        "Clear logs",
        icon=ft.Icons.DELETE_OUTLINE,
        on_click=on_clear_logs,
    )

    logs_panel = ft.ExpansionTile(
        title=ft.Text("Live Logs", weight=ft.FontWeight.W_600),
        subtitle=log_file_text,
        trailing=clear_btn,
        expanded=True,
        maintain_state=True,
        expand=True,
        controls=[log_box],
    )

    page.add(
        ft.Row(
            [
                ft.Text("Telegram Status Tracker", size=22, weight=ft.FontWeight.BOLD),
                status_chip,
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        ),
        ft.Row([api_id_field, api_hash_field]),
        ft.Row([targets_field, start_btn, stop_btn]),
        ft.Divider(),
        ft.Text("Tracked Users", weight=ft.FontWeight.W_600),
        ft.Container(
            content=user_statuses_column,
            border=ft.Border.all(1, ft.Colors.WHITE_24),
            border_radius=8,
            padding=8,
        ),
        logs_panel,
    )

    page.run_task(drain_logs_loop)


if __name__ == "__main__":
    if is_gui_disabled():
        asyncio.run(run_cli_tracker())
    else:
        ft.run(main)
