"""Tests run on a real PostgreSQL. TEST_ADMIN_DATABASE_URL must point to a disposable server."""

import base64
import itertools
import json
import os
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import httpx
import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.types import Chat, File, Message, User

from maqadi import db, worker
from maqadi.ai import OpenRouter
from maqadi.bot import build
from maqadi.config import Settings
from maqadi.crypto import Box
from maqadi.service import Service

ADMIN = os.environ.get("TEST_ADMIN_DATABASE_URL", "postgresql://postgres@127.0.0.1:5433/postgres")
TOKEN = "123456:TEST-token"
HUSBAND, WIFE, SON, STRANGER, OTHER = 1001, 1002, 1003, 6666, 2001
NAMES = {HUSBAND: "Ahmad", WIFE: "Noura", SON: "Omar", STRANGER: "Stranger", OTHER: "Other"}


class FakeTelegram(BaseSession):
    """Records everything the bot sends instead of calling Telegram."""

    def __init__(self):
        super().__init__()
        self.sent = []
        self.ids = itertools.count(5000)

    async def make_request(self, bot, method, timeout=None):  # noqa: ASYNC109
        name = type(method).__name__
        self.sent.append((name, method))
        if name == "GetMe":
            return User(id=123456, is_bot=True, first_name="Maqadi", username="maqadi_bot")
        if name == "GetFile":
            return File(file_id="f", file_unique_id="u", file_path="voice.ogg")
        if name in ("SendMessage", "SendPhoto", "SendDocument"):
            return Message(
                message_id=next(self.ids),
                date=datetime.now(UTC),
                chat=Chat(id=method.chat_id, type="private"),
            )
        return True

    async def stream_content(self, *args, **kwargs):
        yield b"OggS-secret-audio"

    async def close(self):
        pass


class FakeAI:
    """Stands in for OpenRouter and records every request."""

    def __init__(self):
        self.requests = []
        self.reset()

    def reset(self):
        self.requests.clear()
        self.speech = "جيب حليب اثنين وخبز"
        self.items = [
            {
                "name": "حليب",
                "quantity": 2,
                "unit": None,
                "note": None,
                "section": "dairy",
                "urgent": False,
                "uncertain": False,
            },
            {
                "name": "خبز",
                "quantity": None,
                "unit": None,
                "note": None,
                "section": "bakery",
                "urgent": False,
                "uncertain": True,
            },
        ]
        self.refuse_models = set()
        self.text_down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append((request.url.path, body))
        if body["model"] in self.refuse_models:
            return httpx.Response(404, json={"error": {"message": "no endpoints"}})
        if request.url.path.endswith("transcriptions"):
            return httpx.Response(200, json={"text": self.speech})
        if self.text_down:
            return httpx.Response(503)
        content = json.dumps({"items": self.items}, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


class Rig:
    def __init__(self, settings, service, bot, telegram, ai):
        self.settings, self.service, self.bot = settings, service, bot
        self.telegram, self.ai = telegram, ai
        self.dispatcher = build(settings, service)
        self.updates = itertools.count(1)

    async def feed(self, body: dict, update_id=None):
        """Sends an update through the same queue as production."""
        update_id = update_id or next(self.updates)
        start = len(self.telegram.sent)
        await worker.enqueue(self.service, json.dumps(body | {"update_id": update_id}), update_id)
        while await worker.run_one_job(self.service, self.bot, self.dispatcher):
            pass
        return self.telegram.sent[start:]

    def person(self, user_id, username=None):
        return {
            "id": user_id,
            "is_bot": False,
            "first_name": NAMES[user_id],
            "username": username or NAMES[user_id].lower(),
        }

    async def say(self, user_id, text=None, update_id=None, username=None, **extra):
        message = {
            "message_id": 10,
            "date": 1,
            "from": self.person(user_id, username),
            "chat": {"id": user_id, "type": "private"},
            **extra,
        }
        if text is not None:
            message["text"] = text
            if text.startswith("/"):
                message["entities"] = [
                    {"type": "bot_command", "offset": 0, "length": len(text.split()[0])}
                ]
        return await self.feed({"message": message}, update_id)

    async def voice(self, user_id, seconds=5, update_id=None):
        return await self.say(
            user_id,
            update_id=update_id,
            voice={"file_id": "f", "file_unique_id": "u", "duration": seconds},
        )

    async def tap(self, user_id, data):
        return await self.feed(
            {
                "callback_query": {
                    "id": "1",
                    "from": self.person(user_id),
                    "chat_instance": "1",
                    "data": data,
                    "message": {
                        "message_id": 11,
                        "date": 1,
                        "text": "x",
                        "chat": {"id": user_id, "type": "private"},
                    },
                }
            }
        )

    async def invite_code(self, owner, username=""):
        sent = await self.say(owner, f"/invite {username}".strip())
        photo = next((m for n, m in sent if n == "SendPhoto"), None)
        assert photo, texts(sent)
        return photo.caption.split("start=")[1].split()[0]

    async def join(self, owner, person):
        code = await self.invite_code(owner)
        await self.say(person, f"/start {code}")
        sent = await self.tap(person, f"ia:{code}")
        ask = next(m for n, m in sent if n == "SendMessage" and m.chat_id == owner)
        return await self.tap(owner, ask.reply_markup.inline_keyboard[0][0].callback_data)

    async def items(self, user_id):
        async with db.as_user(user_id) as con:
            return await self.service.items(con)


def texts(sent) -> str:
    return "\n".join(str(getattr(m, "text", None) or getattr(m, "caption", None) or "") for _, m in sent)


@pytest.fixture(scope="session")
async def database():
    admin = await asyncpg.connect(ADMIN)
    await admin.execute("drop database if exists maqadi_test with (force)")
    await admin.execute("create database maqadi_test")
    await admin.close()
    parts = urlsplit(ADMIN)
    url = urlunsplit(parts._replace(path="/maqadi_test"))
    assert await db.migrate(url, "app'pass") == ["001_init.sql", "002_shopping.sql"]
    assert await db.migrate(url, "app-pass") == []  # safe to run again
    app = urlunsplit(
        parts._replace(netloc=f"maqadi_app:app-pass@{parts.hostname}:{parts.port}", path="/maqadi_test")
    )
    await db.connect(app)
    yield url
    await db.close()


@pytest.fixture
async def admin(database):
    con = await asyncpg.connect(database)
    yield con
    await con.close()


@pytest.fixture
async def rig(admin):
    await admin.execute(
        "truncate users, seen_updates, jobs, audit_log, login_requests restart identity cascade"
    )
    settings = Settings(
        _env_file=None,
        bot_token=TOKEN,
        database_url="unused",
        data_key=base64.b64encode(b"k" * 32).decode(),
        owner_ids=f"{HUSBAND}, {OTHER}",
        openrouter_api_key="key",
        public_url="https://maqadi.test",
        webhook_secret="s" * 32,
        messages_per_minute=1000,
    )
    ai, telegram = FakeAI(), FakeTelegram()
    router = OpenRouter(settings, httpx.MockTransport(ai))
    rig = Rig(
        settings, Service(Box(settings.data_key), router), Bot(TOKEN, session=telegram), telegram, ai
    )
    yield rig
    await router.close()


@pytest.fixture
async def family(rig):
    await rig.say(HUSBAND, "/start")
    await rig.tap(HUSBAND, "new")
    await rig.join(HUSBAND, WIFE)
    return rig
