"""python -m maqadi app | worker | migrate"""

import asyncio
import logging
import sys

import uvicorn
from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError
from aiogram.types import BotCommand, MenuButtonDefault, MenuButtonWebApp, WebAppInfo

from . import db, worker
from .ai import OpenRouter
from .api import create_app
from .bot import build
from .config import get_settings
from .crypto import Box
from .service import Service

log = logging.getLogger("maqadi")
UPDATES = ["message", "callback_query"]
COMMANDS = {
    "list": "القائمة",
    "ask": "أنا في السوق، تحتاجون شيئًا؟",
    "invite": "دعوة فرد",
    "family": "العائلة",
    "settings": "الإعدادات",
    "privacy": "الخصوصية",
    "export": "نسخة من بياناتي",
    "delete_me": "حذف حسابي",
}


async def poll(service: Service, bot: Bot) -> None:
    """Fetches messages from Telegram without a domain or an open port."""
    await bot.delete_webhook()
    offset = None
    while True:
        try:
            updates = await bot.get_updates(offset, timeout=50, allowed_updates=UPDATES)
        except TelegramNetworkError:
            await asyncio.sleep(3)
            continue
        for update in updates:
            text = update.model_dump_json(exclude_none=True, by_alias=True)
            await worker.enqueue(service, text, update.update_id)
            offset = update.update_id + 1


async def main(command: str) -> None:
    if command == "migrate":
        log.info("applied: %s", await db.migrate_from_env() or "nothing new")
        return
    settings = get_settings()
    await db.connect(settings.database_url)
    ai = OpenRouter(settings)
    service = Service(Box(settings.data_key), ai)
    bot = Bot(settings.bot_token)
    try:
        if command == "worker":
            await worker.run(service, bot, build(settings, service), settings)
        elif command == "app":
            await bot.set_my_commands(
                [BotCommand(command=c, description=d) for c, d in COMMANDS.items()]
            )
            if not settings.public_url:
                await bot.set_chat_menu_button(menu_button=MenuButtonDefault())
                await poll(service, bot)
                return
            await bot.set_webhook(
                f"{settings.public_url}/telegram",
                secret_token=settings.webhook_secret,
                allowed_updates=UPDATES,
            )
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="القائمة", web_app=WebAppInfo(url=settings.public_url))
            )
            app = create_app(settings, service, bot, (await bot.me()).username)
            server = uvicorn.Server(
                uvicorn.Config(app, host="0.0.0.0", port=8000, access_log=False, server_header=False)
            )
            await server.serve()
    finally:
        await ai.close()
        await bot.session.close()
        await db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # These libraries can log addresses or message details.
    for name in ("httpx", "httpcore", "aiogram", "aiohttp"):
        logging.getLogger(name).setLevel(logging.WARNING)
    if len(sys.argv) != 2 or sys.argv[1] not in ("app", "worker", "migrate"):
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1]))
