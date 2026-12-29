"""What people can do with lists. Used by both the bot and the list screen."""

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from . import db
from .ai import AIError, OpenRouter
from .crypto import Box
from .parsing import Item, normalise, read_simply

log = logging.getLogger(__name__)
SETTING_FIELDS = (
    "group_minutes",
    "daily_hour",
    "quiet_start",
    "quiet_end",
    "urgent_ignores_quiet",
    "show_names",
    "tell_bought",
)


@dataclass
class Row:
    id: UUID
    name: str
    quantity: Decimal | None
    unit: str | None
    note: str | None
    section: str
    urgent: bool
    uncertain: bool
    status: str
    added_by: int | None
    created_at: datetime

    @property
    def label(self) -> str:
        text = ("🔴 " if self.urgent else "") + self.name
        if self.quantity is not None:
            text += (
                f" × {number(self.quantity)}"
                if not self.unit
                else (f" {number(self.quantity)} {self.unit}")
            )
        if self.note:
            text += f" ({self.note})"
        return text + (" ؟" if self.uncertain else "")


@dataclass
class Added:
    added: list[Row] = field(default_factory=list)
    duplicates: list[tuple[Row, Decimal]] = field(default_factory=list)


def is_quiet(hour: int, settings: dict) -> bool:
    start, end = settings["quiet_start"], settings["quiet_end"]
    if start is None or start == end:
        return False
    return start <= hour < end if start < end else hour >= start or hour < end


def number(value: Decimal) -> str:
    return f"{value.normalize():f}"


class Service:
    def __init__(self, box: Box, ai: OpenRouter):
        self.box = box
        self.ai = ai

    # People ------------------------------------------------------------------

    async def save_user(self, user_id: int, name: str) -> None:
        name = " ".join("".join(c if c.isprintable() else " " for c in name).split())[:80]
        async with db.as_user(user_id) as con:
            await con.execute(
                "insert into users (id, name) values ($1, $2) "
                "on conflict (id) do update set name = excluded.name",
                user_id,
                name or "؟",
            )

    async def allow(self, user_id: int, kind: str, limit: int, window: str) -> bool:
        async with db.pool.acquire() as con:
            used = await con.fetchval(
                "insert into usage (user_id, kind, bucket) values ($1, $2, date_trunc($3, now())) "
                "on conflict (user_id, kind, bucket) do update set n = usage.n + 1 returning n",
                user_id,
                kind,
                window,
            )
        return used <= limit

    async def list_id(self, con) -> UUID | None:
        return await con.fetchval("select id from lists order by created_at limit 1")

    async def family(self, con):
        return await con.fetch(
            "select u.id, u.name, m.role from family_members m join users u on u.id = m.user_id "
            "order by m.joined_at"
        )

    # Items -------------------------------------------------------------------

    async def understand(self, text: str) -> list[Item]:
        """AI first. If it is unavailable, typed lists still work."""
        if self.ai.s.openrouter_api_key:
            try:
                return await self.ai.extract(text)
            except AIError as error:
                log.warning("item extraction failed, using the simple reader: %s", error)
        return read_simply(text)

    def _row(self, record) -> Row:
        context = str(record["id"])
        return Row(
            id=record["id"],
            name=self.box.open(record["name_enc"], context + "/name"),
            note=record["note_enc"] and self.box.open(record["note_enc"], context + "/note"),
            **{
                k: record[k]
                for k in (
                    "quantity",
                    "unit",
                    "section",
                    "urgent",
                    "uncertain",
                    "status",
                    "added_by",
                    "created_at",
                )
            },
        )

    async def items(self, con, closed_hours: int = 2) -> list[Row]:
        records = await con.fetch(
            "select * from items where status = 'needed' or (status <> 'removed' "
            "and closed_at > now() - make_interval(hours => $1)) order by created_at, id",
            closed_hours,
        )
        return [self._row(r) for r in records]

    async def item(self, con, item_id: UUID, lock: bool = False) -> Row | None:
        record = await con.fetchrow(
            "select * from items where id = $1" + (" for update" if lock else ""),  # noqa: S608
            item_id,
        )
        return record and self._row(record)

    async def add(self, user_id: int, found: list[Item], job_id: int | None = None) -> Added:
        result = Added()
        async with db.as_user(user_id) as con:
            list_id = await self.list_id(con)
            if list_id is None:
                raise PermissionError("no list")
            # One writer per list at a time, so two people cannot add the same item twice.
            await con.execute("select pg_advisory_xact_lock(hashtextextended($1, 0))", str(list_id))
            if job_id is not None:
                before = await con.fetch("select * from items where source_job = $1", job_id)
                if before:  # this message was already handled
                    result.added = [self._row(r) for r in before if r["status"] == "needed"]
                    return result
            for item in found:
                key = self.box.fingerprint(normalise(item.name), str(list_id))
                same = await con.fetchrow(
                    "select * from items where list_id = $1 and name_key = $2 "
                    "and status = 'needed' and unit is not distinct from $3 limit 1",
                    list_id,
                    key,
                    item.unit,
                )
                if same:
                    result.duplicates.append((self._row(same), item.quantity or Decimal(1)))
                    continue
                item_id = await con.fetchval("select gen_random_uuid()")
                record = await con.fetchrow(
                    "insert into items (id, list_id, name_enc, name_key, note_enc, quantity, unit, "
                    "section, urgent, uncertain, added_by, source_job) "
                    "values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12) returning *",
                    item_id,
                    list_id,
                    self.box.seal(item.name, f"{item_id}/name"),
                    key,
                    item.note and self.box.seal(item.note, f"{item_id}/note"),
                    item.quantity,
                    item.unit,
                    item.section,
                    item.urgent,
                    item.uncertain,
                    user_id,
                    job_id,
                )
                await con.execute("select queue_new($1)", item_id)
                result.added.append(self._row(record))
        return result

    async def set_status(self, user_id: int, item_id: UUID, status: str) -> Row | None:
        """Safe to repeat: ticking an item that is already ticked changes nothing."""
        async with db.as_user(user_id) as con:
            row = await self.item(con, item_id, lock=True)
            if row is None or row.status in (status, "removed"):
                return row
            await con.execute(
                "update items set status = $2::text, "
                "bought_by = case when $2::text = 'bought' then $3::bigint end, "
                "closed_at = case when $2::text <> 'needed' then now() end where id = $1",
                item_id,
                status,
                user_id,
            )
            await con.execute(
                "delete from notify_queue where item_id = $1 and kind = $2",
                item_id,
                "closed" if status == "needed" else "new",
            )
            if status in ("bought", "unavailable"):
                await con.execute("select queue_closed($1)", item_id)
            row.status = status
            return row

    async def replace(self, user_id: int, item_id: UUID, new: Item) -> Row | None:
        async with db.as_user(user_id) as con:
            list_id = await con.fetchval(
                "select list_id from items where id = $1 and status = 'needed'", item_id
            )
            if list_id is None:
                return None
            await con.execute(
                "update items set name_enc = $2, name_key = $3, note_enc = $4, quantity = $5, "
                "unit = $6, section = $7, urgent = $8, uncertain = false where id = $1",
                item_id,
                self.box.seal(new.name, f"{item_id}/name"),
                self.box.fingerprint(normalise(new.name), str(list_id)),
                new.note and self.box.seal(new.note, f"{item_id}/note"),
                new.quantity,
                new.unit,
                new.section,
                new.urgent,
            )
            return await self.item(con, item_id)

    async def increase(self, user_id: int, item_id: UUID, extra: Decimal) -> Row | None:
        async with db.as_user(user_id) as con:
            await con.execute(
                "update items set quantity = least(coalesce(quantity, 1) + $2, 10000) "
                "where id = $1 and status = 'needed'",
                item_id,
                extra,
            )
            return await self.item(con, item_id)

    # Settings and personal data ------------------------------------------------

    async def settings(self, con, user_id: int) -> dict:
        await con.execute("insert into settings (user_id) values ($1) on conflict do nothing", user_id)
        record = await con.fetchrow("select * from settings where user_id = $1", user_id)
        return {name: record[name] for name in SETTING_FIELDS}

    async def save_settings(self, user_id: int, changes: dict) -> dict:
        async with db.as_user(user_id) as con:
            current = await self.settings(con, user_id)
            unknown = set(changes) - set(current)
            if unknown:
                raise ValueError("unknown setting")
            current |= changes
            columns = ", ".join(f"{name} = ${i}" for i, name in enumerate(SETTING_FIELDS, 2))
            await con.execute(
                f"update settings set {columns} where user_id = $1",  # noqa: S608
                user_id,
                *(current[name] for name in SETTING_FIELDS),
            )
            return current

    async def export(self, user_id: int) -> str:
        """Everything held about this person, and the items they added."""
        async with db.as_user(user_id) as con:
            user = await con.fetchrow("select id, name, created_at from users where id = $1", user_id)
            records = await con.fetch("select * from items where added_by = $1", user_id)
            data = {
                "user": dict(user),
                "settings": await self.settings(con, user_id),
                "items_added": [vars(self._row(r)) for r in records],
            }
        return json.dumps(data, ensure_ascii=False, indent=2, default=str)
