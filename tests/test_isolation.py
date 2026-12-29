"""One family must never reach another, even if the application code has a mistake."""

import asyncpg
import pytest

from maqadi import db

from .conftest import HUSBAND, OTHER, WIFE

PRIVATE = ("families", "family_members", "lists", "list_members", "items", "settings", "sessions")


@pytest.fixture
async def two_families(family):
    await family.say(OTHER, "/start")
    await family.tap(OTHER, "new")
    await family.say(WIFE, "حليب")
    await family.say(OTHER, "/settings")
    await family.say(WIFE, "/settings")
    return family


async def test_database_hides_the_other_family(two_families):
    async with db.as_user(OTHER) as con:
        assert await con.fetchval("select count(*) from items") == 0
        assert await con.fetchval("select count(*) from family_members") == 1
        assert await con.fetchval("select count(*) from settings") == 1
        assert {r["id"] for r in await con.fetch("select id from users")} == {OTHER}


async def test_database_hides_everything_without_a_user(two_families):
    for table in (*PRIVATE, "users"):
        assert await db.pool.fetchval(f"select count(*) from {table}") == 0, table


async def test_other_family_cannot_change_items(two_families, admin):
    item = (await two_families.items(WIFE))[0]
    for data in (f"t:{item.id}", f"u:{item.id}", f"r:{item.id}", f"e:{item.id}", f"d:{item.id}:5"):
        await two_families.tap(OTHER, data)
    async with db.as_user(OTHER) as con:
        assert await con.execute("update items set status = 'removed'") == "UPDATE 0"
        await con.execute("select queue_new($1), queue_closed($1)", item.id)
    assert await admin.fetchval("select count(*) from notify_queue where user_id = $1", OTHER) == 0
    row = (await two_families.items(WIFE))[0]
    assert (row.status, row.quantity) == (item.status, item.quantity)


async def test_other_family_cannot_insert_into_the_list(two_families, admin):
    target = await admin.fetchval("select list_id from items limit 1")
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        async with db.as_user(OTHER) as con:
            await con.execute(
                "insert into items (list_id, name_enc, name_key, added_by) values ($1,'x','x',$2)",
                target,
                OTHER,
            )


@pytest.mark.parametrize(
    "statement",
    [
        "insert into family_members select 2001, id, 'member', now() from families",
        "insert into list_members select id, 2001 from lists",
        "update families set member_limit = 99",
        "update users set id = 1",
        "delete from items",
        "select * from invites",
        "select * from audit_log",
        "select * from asks",
        "select * from ask_people",
        "alter table items disable row level security",
    ],
)
async def test_app_cannot_touch_membership_or_security(two_families, statement):
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        async with db.as_user(OTHER) as con:
            await con.execute(statement)


async def test_every_private_table_has_row_security(admin):
    unprotected = {
        r["relname"]
        for r in await admin.fetch(
            "select relname from pg_class where relkind = 'r' and not relrowsecurity "
            "and relnamespace = 'public'::regnamespace"
        )
    }
    assert unprotected == {
        "migrations",
        "seen_updates",
        "jobs",
        "notify_queue",
        "usage",
        "login_requests",
    }


async def test_app_refuses_an_admin_connection(database):
    before = db.pool
    with pytest.raises(RuntimeError):
        await db.connect(database)
    db.pool = before


async def test_content_is_encrypted_at_rest(two_families, admin):
    rows = await admin.fetch("select * from items")
    dump = b"".join(v for r in rows for v in r.values() if isinstance(v, bytes))
    assert dump and "حليب".encode() not in dump
    assert HUSBAND
