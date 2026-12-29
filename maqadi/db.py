"""Database access. Every query about a person runs as that person, under row-level security."""

import importlib.resources
import os
from contextlib import asynccontextmanager

import asyncpg

pool: asyncpg.Pool | None = None


async def connect(url: str) -> asyncpg.Pool:
    global pool
    pool = await asyncpg.create_pool(url, min_size=1, max_size=10)
    row = await pool.fetchrow(
        "select rolsuper or rolbypassrls as unsafe from pg_roles where rolname = current_user"
    )
    if row["unsafe"]:
        await pool.close()
        raise RuntimeError("DATABASE_URL must use maqadi_app, not a role that skips row security")
    return pool


async def close() -> None:
    if pool:
        await pool.close()


@asynccontextmanager
async def as_user(user_id: int):
    """A transaction that can only see what this person may see."""
    async with pool.acquire() as con, con.transaction():
        await con.execute("select set_config('app.user_id', $1, true)", str(user_id))
        yield con


async def migrate(admin_url: str, app_password: str) -> list[str]:
    con = await asyncpg.connect(admin_url)
    done = []
    try:
        await con.execute("select pg_advisory_lock(7201)")
        verb = (
            "alter"
            if await con.fetchval("select 1 from pg_roles where rolname = 'maqadi_app'")
            else "create"
        )
        await con.execute(
            await con.fetchval(
                f"select format('{verb} role maqadi_app "
                "login nosuperuser nobypassrls password %L', $1::text)",
                app_password,
            )
        )
        await con.execute("create table if not exists migrations (name text primary key)")
        folder = importlib.resources.files("maqadi") / "migrations"
        for file in sorted(folder.iterdir(), key=lambda f: f.name):
            if not file.name.endswith(".sql"):
                continue
            if await con.fetchval("select 1 from migrations where name = $1", file.name):
                continue
            async with con.transaction():
                await con.execute(file.read_text(encoding="utf-8"))
                await con.execute("insert into migrations values ($1)", file.name)
            done.append(file.name)
    finally:
        await con.close()
    return done


async def migrate_from_env() -> list[str]:
    return await migrate(os.environ["ADMIN_DATABASE_URL"], os.environ["APP_DB_PASSWORD"])
