"""Handles queued Telegram messages, sends grouped notifications, and deletes old data."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Update

from . import db
from .config import Settings
from .service import Service, is_quiet
from .shopping import send_reminders

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 3


async def enqueue(service: Service, update_json: str, update_id: int) -> bool:
    """Stores a Telegram update once, encrypted. A repeated delivery is ignored."""
    async with db.pool.acquire() as con, con.transaction():
        fresh = await con.fetchval(
            "insert into seen_updates (id) values ($1) on conflict do nothing returning true",
            update_id,
        )
        if fresh:
            await con.execute(
                "insert into jobs (payload) values ($1)", service.box.seal(update_json, "job")
            )
            await con.execute("select pg_notify('jobs', '')")
    return bool(fresh)


async def run_one_job(service: Service, bot: Bot, dispatcher: Dispatcher) -> bool:
    job = await db.pool.fetchrow(
        "update jobs set attempts = attempts + 1, run_at = now() + interval '10 minutes' "
        "where id = (select id from jobs where run_at <= now() order by id "
        "for update skip locked limit 1) returning id, payload, attempts"
    )
    if job is None:
        return False
    try:
        update = Update.model_validate_json(
            service.box.open(job["payload"], "job"), context={"bot": bot}
        )
        await dispatcher.feed_update(bot, update, job_id=job["id"])
    except TelegramForbiddenError:
        pass  # the person blocked the bot
    except Exception as error:  # only the type is logged: messages could hold private text
        log.error("job %s failed on attempt %s: %s", job["id"], job["attempts"], type(error).__name__)
        if job["attempts"] < MAX_ATTEMPTS:
            await db.pool.execute(
                "update jobs set run_at = now() + interval '10 seconds' where id = $1", job["id"]
            )
            return True
    await db.pool.execute("delete from jobs where id = $1", job["id"])
    return True


def send_time(now: datetime, s: dict, urgent: bool) -> datetime:
    """The first moment at or after `now` when this person accepts a notification."""

    def next_hour(moment: datetime, hour: int) -> datetime:
        target = moment.replace(hour=hour, minute=0, second=0, microsecond=0)
        return target if target > moment else target + timedelta(days=1)

    if urgent and s["urgent_ignores_quiet"]:
        return now
    if not urgent and s["daily_hour"] is not None:
        return now if now.hour == s["daily_hour"] else next_hour(now, s["daily_hour"])
    if is_quiet(now.hour, s):
        return next_hour(now, s["quiet_end"])
    return now


def compose(new: list, closed: list, show_names: bool) -> str:
    urgent = any(i.urgent for i in new)
    lines = []
    if new:
        lines.append(f"{'🔴 عاجل: ' if urgent else '🛒 '}أصناف جديدة: {len(new)}")
        if show_names:
            lines += [f"• {i.label}" for i in new[:20]]
    for status, title in (("bought", "✅ تم شراء"), ("unavailable", "🚫 غير متوفر")):
        some = [i for i in closed if i.status == status]
        if some:
            lines.append(f"{title}: {len(some)}")
            if show_names:
                lines += [f"• {i.label}" for i in some[:20]]
    return "\n".join(lines)


async def notify_person(
    service: Service, bot: Bot, settings: Settings, user_id: int, now: datetime | None = None
) -> bool:
    now = now or datetime.now(UTC)
    local = now.astimezone(ZoneInfo(settings.timezone))
    async with db.as_user(user_id) as con:
        rows = await con.fetch(
            "select item_id, kind, urgent from notify_queue where user_id = $1 for update skip locked",
            user_id,
        )
        prefs = await service.settings(con, user_id)
        urgent = any(r["urgent"] for r in rows)
        shopping = await con.fetchval(
            "select shopping_until > $2 from users where id = $1", user_id, now
        )
        allowed = local if shopping else send_time(local, prefs, urgent)
        if allowed > local:
            await con.execute("update notify_queue set due_at = $2 where user_id = $1", user_id, allowed)
            return False
        items = {r["item_id"]: await service.item(con, r["item_id"]) for r in rows}
        new = [items[r["item_id"]] for r in rows if r["kind"] == "new"]
        closed = [items[r["item_id"]] for r in rows if r["kind"] == "closed"]
        text = compose(
            [i for i in new if i and i.status == "needed"],
            [i for i in closed if i],
            prefs["show_names"],
        )
        if text:
            button = InlineKeyboardButton(text="📋 افتح القائمة", callback_data="list")
            try:
                await bot.send_message(
                    user_id, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button]])
                )
            except TelegramForbiddenError:
                pass
        # Deleted only after sending: a crash repeats a notification rather than losing it.
        await con.executemany(
            "delete from notify_queue where user_id = $1 and item_id = $2 and kind = $3",
            [(user_id, r["item_id"], r["kind"]) for r in rows],
        )
        return bool(text)


async def notify_due(service: Service, bot: Bot, settings: Settings) -> None:
    people = await db.pool.fetch("select distinct user_id from notify_queue where due_at <= now()")
    for person in people:
        try:
            await notify_person(service, bot, settings, person["user_id"])
        except Exception as error:
            log.error("notification failed: %s", type(error).__name__)
            await db.pool.execute(
                "update notify_queue set due_at = now() + interval '1 minute' where user_id = $1",
                person["user_id"],
            )


async def run(service: Service, bot: Bot, dispatcher: Dispatcher, settings: Settings) -> None:
    wake = asyncio.Event()

    async def jobs():
        while True:
            try:
                while await run_one_job(service, bot, dispatcher):
                    pass
            except Exception as error:
                log.error("worker problem: %s", type(error).__name__)
                await asyncio.sleep(2)
            wake.clear()
            try:
                await asyncio.wait_for(wake.wait(), 2)
            except TimeoutError:
                pass

    async def every(seconds: int, work):
        while True:
            try:
                await work()
            except Exception as error:
                log.error("scheduled work failed: %s", type(error).__name__)
            await asyncio.sleep(seconds)

    async with db.pool.acquire() as listener:
        await listener.add_listener("jobs", lambda *_: wake.set())
        await asyncio.gather(
            *(jobs() for _ in range(4)),
            every(5, lambda: notify_due(service, bot, settings)),
            every(15, lambda: send_reminders(service, bot, settings)),
            every(3600, lambda: db.pool.execute("select cleanup($1)", settings.item_days)),
        )
