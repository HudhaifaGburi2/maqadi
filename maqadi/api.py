"""The web server: receives Telegram messages and serves the list screen."""

import hashlib
import hmac
import json
import secrets
import time
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qsl
from uuid import UUID

import asyncpg
from aiogram import Bot
from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import db
from .config import Settings
from .crypto import token_hash
from .parsing import SECTIONS
from .service import Row, Service
from .shopping import ask_house
from .worker import enqueue

SESSION, BROWSER = "__Host-session", "__Host-login"
MAX_AGE = 24 * 3600
CSP = (
    "default-src 'self'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors https://web.telegram.org"
)


def check_init_data(raw: str, bot_token: str, now: float | None = None) -> dict | None:
    """Verifies that Telegram signed these account details, recently, for this bot."""
    try:
        pairs = parse_qsl(raw, strict_parsing=True, keep_blank_values=True)
        fields = dict(pairs)
        if len(fields) != len(pairs):
            return None
        given = fields.pop("hash")
        text = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        expected = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), given.encode()):
            return None
        age = (now or time.time()) - int(fields["auth_date"])
        if not -60 <= age <= MAX_AGE:
            return None
        user = json.loads(fields["user"])
        return user if isinstance(user["id"], int) else None
    except (KeyError, ValueError, TypeError):
        return None


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewItems(Strict):
    text: str = Field(min_length=1, max_length=2000)


class Change(Strict):
    status: Literal["needed", "bought", "unavailable", "removed"] | None = None
    text: str | None = Field(default=None, min_length=1, max_length=200)
    add: Decimal | None = Field(default=None, gt=0, le=10000)


class Prefs(Strict):
    group_minutes: Literal[0, 5, 15, 30, 60]
    daily_hour: int | None = Field(ge=0, le=23)
    quiet_start: int | None = Field(ge=0, le=23)
    quiet_end: int | None = Field(ge=0, le=23)
    urgent_ignores_quiet: bool
    show_names: bool
    tell_bought: bool


def device_name(agent: str) -> str:
    system = next(
        (
            n
            for key, n in (
                ("iPhone", "iPhone"),
                ("iPad", "iPad"),
                ("Android", "Android"),
                ("Windows", "Windows"),
                ("Mac OS", "Mac"),
                ("Linux", "Linux"),
            )
            if key in agent
        ),
        "جهاز غير معروف",
    )
    browser = next(
        (
            n
            for key, n in (
                ("Edg", "Edge"),
                ("Firefox", "Firefox"),
                ("Chrome", "Chrome"),
                ("CriOS", "Chrome"),
                ("Safari", "Safari"),
            )
            if key in agent
        ),
        "",
    )
    return f"{system} {browser}".strip()


def show(row: Row) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "label": row.label,
        "section": row.section,
        "status": row.status,
        "urgent": row.urgent,
        "uncertain": row.uncertain,
    }


def create_app(
    settings: Settings, service: Service, bot: Bot, bot_username: str, lifespan=None
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def safety(request: Request, call_next):
        if int(request.headers.get("content-length") or 0) > 1_000_000:
            return JSONResponse({"detail": "too large"}, 413)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def bad_request(*_):
        return JSONResponse({"detail": "bad request"}, 422)  # never echo what was sent

    @app.exception_handler(asyncpg.RaiseError)
    async def refused(_, error: asyncpg.RaiseError):
        return JSONResponse({"detail": error.args[0]}, 409)

    async def current_user(
        request: Request,
        authorization: Annotated[str, Header()] = "",
        session: Annotated[str, Cookie(alias=SESSION)] = "",
        x_maqadi: Annotated[str, Header()] = "",
    ) -> int:
        user_id = None
        if authorization.startswith("tma "):
            user = check_init_data(authorization[4:], settings.bot_token)
            user_id = user and user["id"]
        elif session:
            # The cookie is SameSite=Strict; the header is a second guard against other sites.
            if request.method != "GET" and x_maqadi != "1":
                raise HTTPException(403)
            user_id = await db.pool.fetchval("select session_owner($1)", token_hash(session))
        if not user_id:
            raise HTTPException(401)
        async with db.as_user(user_id) as con:
            if await con.fetchval("select my_family()") is None:
                raise HTTPException(403, "no_family")
        if not await service.allow(user_id, "api", 240, "minute"):
            raise HTTPException(429)
        return user_id

    User = Annotated[int, Depends(current_user)]

    @app.get("/health")
    async def health():
        await db.pool.fetchval("select 1")
        return {"ok": True}

    @app.post("/telegram")
    async def telegram(
        request: Request,
        x_telegram_bot_api_secret_token: Annotated[str, Header()] = "",
    ):
        if not settings.webhook_secret or not hmac.compare_digest(
            x_telegram_bot_api_secret_token.encode(), settings.webhook_secret.encode()
        ):
            raise HTTPException(403)
        body = await request.body()
        try:
            update_id = int(json.loads(body)["update_id"])
        except (ValueError, KeyError, TypeError):
            raise HTTPException(400) from None
        await enqueue(service, body.decode(), update_id)
        return {}

    # The list screen -------------------------------------------------------------

    @app.get("/api/state")
    async def state(user_id: User):
        async with db.as_user(user_id) as con:
            return {
                "me": user_id,
                "family": [
                    {"id": p["id"], "name": p["name"], "role": p["role"]}
                    for p in await service.family(con)
                ],
                "items": [show(i) for i in await service.items(con)],
                "sections": SECTIONS,
                "settings": await service.settings(con, user_id),
            }

    @app.post("/api/items")
    async def add(new: NewItems, user_id: User):
        if not await service.allow(user_id, "message", settings.messages_per_minute, "minute"):
            raise HTTPException(429)
        result = await service.add(user_id, await service.understand(new.text))
        return {
            "added": [show(i) for i in result.added],
            "duplicates": [show(i) | {"extra": str(extra)} for i, extra in result.duplicates],
        }

    @app.patch("/api/items/{item_id}")
    async def change(item_id: UUID, body: Change, user_id: User):
        if len(body.model_dump(exclude_none=True)) != 1:
            raise HTTPException(422, "send exactly one change")
        if body.status:
            row = await service.set_status(user_id, item_id, body.status)
        elif body.add:
            row = await service.increase(user_id, item_id, body.add)
        else:
            found = await service.understand(body.text)
            row = found and await service.replace(user_id, item_id, found[0])
        if not row:
            raise HTTPException(404)
        return show(row)

    @app.post("/api/ask")
    async def ask(user_id: User):
        asked = await ask_house(service, bot, settings, user_id)
        if asked is None:
            raise HTTPException(429)
        return {"asked": asked}

    @app.put("/api/settings")
    async def save_settings(prefs: Prefs, user_id: User):
        if (prefs.quiet_start is None) != (prefs.quiet_end is None):
            raise HTTPException(422)
        return await service.save_settings(user_id, prefs.model_dump())

    @app.get("/api/export")
    async def export(user_id: User):
        return Response(await service.export(user_id), media_type="application/json")

    # Signing in to the optional PWA -------------------------------------------------

    def cookie(response: Response, name: str, value: str, seconds: int):
        response.set_cookie(
            name, value, max_age=seconds, httponly=True, secure=True, samesite="strict", path="/"
        )

    @app.post("/api/login")
    async def login(request: Request, response: Response):
        waiting = await db.pool.fetchval("select count(*) from login_requests where expires_at > now()")
        if waiting > 200:
            raise HTTPException(429)
        token, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        choices = secrets.SystemRandom().sample(range(10, 100), 3)
        shown = secrets.choice(choices)
        await db.pool.execute(
            "insert into login_requests (token_hash, browser_hash, number, choices, device) "
            "values ($1, $2, $3, $4, $5)",
            token_hash(token),
            token_hash(browser),
            shown,
            choices,
            device_name(request.headers.get("user-agent", "")),
        )
        cookie(response, BROWSER, browser, 120)
        return {"number": shown, "link": f"https://t.me/{bot_username}?start=login_{token}"}

    @app.post("/api/login/check")
    async def login_check(
        request: Request, response: Response, browser: Annotated[str, Cookie(alias=BROWSER)] = ""
    ):
        row = browser and await db.pool.fetchrow(
            "select user_id from login_requests where browser_hash = $1 and expires_at > now()",
            token_hash(browser),
        )
        if not row:
            return {"state": "expired"}
        if row["user_id"] is None:
            return {"state": "waiting"}
        session = secrets.token_urlsafe(32)
        async with db.as_user(row["user_id"]) as con:
            used = await con.fetchval(
                "delete from login_requests where browser_hash = $1 returning true",
                token_hash(browser),
            )
            if not used:
                return {"state": "expired"}
            await con.execute(
                "insert into sessions (token_hash, user_id, device) values ($1, $2, $3)",
                token_hash(session),
                row["user_id"],
                device_name(request.headers.get("user-agent", "")),
            )
        cookie(response, SESSION, session, 30 * 24 * 3600)
        return {"state": "done"}

    @app.get("/api/sessions")
    async def sessions(user_id: User, session: Annotated[str, Cookie(alias=SESSION)] = ""):
        async with db.as_user(user_id) as con:
            rows = await con.fetch(
                "select id, device, last_used, token_hash = $1 as here from sessions "
                "order by last_used desc",
                token_hash(session),
            )
        return [dict(r) for r in rows]

    @app.delete("/api/sessions/{session_id}")
    async def end_session(session_id: UUID, user_id: User):
        async with db.as_user(user_id) as con:
            await con.execute("delete from sessions where id = $1", session_id)
        return {}

    folder = Path(__file__).parent / "web"
    if folder.is_dir():
        app.mount("/", StaticFiles(directory=folder, html=True))
    return app
