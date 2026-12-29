"""Asking the house whether anything is needed, from the bot or the list screen."""

import logging
import re
from contextlib import suppress
from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from . import db
from .config import Settings
from .parsing import normalise
from .service import Service, is_quiet

log = logging.getLogger(__name__)
_NEED = r"(تحتاج|محتاج|تبون|تبغ|تبي|تريد|ناقص|اجيب|اشتري|need|want)"
_THING = r"\b(شي|شيء|شئ|حاجه|غرض|اغراض|anything|something)\b"


def is_question(text: str) -> bool:
    """«تحتاجون شي؟» asks the house; «نحتاج حليب» is an item."""
    text = normalise(text)
    return len(text) <= 80 and bool(re.search(_NEED, text) and re.search(_THING, text))


async def _send(service: Service, bot: Bot, settings: Settings, person: int, ask: UUID, text: str):
    async with db.as_user(person) as con:
        prefs = await service.settings(con, person)
    local = datetime.now(UTC).astimezone(ZoneInfo(settings.timezone))
    with suppress(TelegramAPIError):
        await bot.send_message(
            person,
            text + "\nأرسل تسجيلًا أو اكتب ما تحتاجه الآن.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="لا، شكرًا", callback_data=f"no:{ask}")],
                    [InlineKeyboardButton(text="📋 افتح القائمة", callback_data="list")],
                ]
            ),
            disable_notification=is_quiet(local.hour, prefs),  # arrives, but makes no sound
        )


async def ask_house(service: Service, bot: Bot, settings: Settings, shopper: int) -> int | None:
    """Returns how many people were asked, or None if it was asked too often."""
    if not await service.allow(shopper, "ask", 6, "hour"):
        return None
    async with db.as_user(shopper) as con:
        rows = await con.fetch("select * from start_ask()")
        name = await con.fetchval("select name from users where id = $1", shopper)
    for row in rows:
        await _send(
            service,
            bot,
            settings,
            row["person"],
            row["ask_id"],
            f"🛍 {name} في السوق الآن. تحتاجون شيئًا؟",
        )
    return len(rows)


async def send_reminders(service: Service, bot: Bot, settings: Settings) -> None:
    for row in await db.pool.fetch("select * from take_reminders()"):
        await _send(
            service,
            bot,
            settings,
            row["person"],
            row["ask_id"],
            f"⏰ {row['shopper_name']} ما زال في السوق. هل ينقصكم شيء؟",
        )
