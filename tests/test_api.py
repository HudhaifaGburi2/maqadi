import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import httpx
import pytest

from maqadi.api import check_init_data, create_app

from .conftest import HUSBAND, OTHER, STRANGER, TOKEN, WIFE


def sign(user_id, token=TOKEN, age=0, **extra):
    fields = {"auth_date": str(int(time.time()) - age), "user": json.dumps({"id": user_id}), **extra}
    text = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    return urlencode(fields | {"hash": hmac.new(key, text.encode(), hashlib.sha256).hexdigest()})


def as_person(user_id):
    return {"Authorization": f"tma {sign(user_id)}"}


@pytest.fixture
async def web(family):
    app = create_app(family.settings, family.service, family.bot, "maqadi_bot")
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url="https://maqadi.test") as client:
        client.app = app
        yield client


def test_signature_checks():
    assert check_init_data(sign(1), TOKEN)["id"] == 1
    assert check_init_data(sign(1, token="9:other"), TOKEN) is None
    assert check_init_data(sign(1, age=90000), TOKEN) is None
    assert check_init_data(sign(1, age=-3600), TOKEN) is None
    assert check_init_data(sign(1).replace("%3A+1", "%3A+2"), TOKEN) is None
    assert check_init_data(sign(1) + "&user=%7B%22id%22%3A2%7D", TOKEN) is None
    for junk in ("", "hash=1", "a", "hash=%D8%A3&auth_date=1"):
        assert check_init_data(junk, TOKEN) is None


async def test_every_private_address_needs_a_member(web):
    checked = 0
    for route in web.app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/api") or path.startswith("/api/login"):
            continue
        url = path.replace("{item_id}", "0" * 8 + "-0000-0000-0000-" + "0" * 12).replace(
            "{session_id}", "0" * 8 + "-0000-0000-0000-" + "0" * 12
        )
        for method in route.methods - {"HEAD"}:
            body = {"text": "x"} if method in ("POST", "PATCH", "PUT") else None
            assert (await web.request(method, url, json=body)).status_code in (401, 422)
            reply = await web.request(method, url, json=body, headers=as_person(STRANGER))
            assert reply.status_code in (403, 422) and "x" not in reply.text.replace("ex", "")
            checked += 1
    assert checked >= 7


async def test_list_screen(web, family):
    reply = await web.post("/api/items", json={"text": "حليب وخبز"}, headers=as_person(WIFE))
    item = reply.json()["added"][0]
    url = f"/api/items/{item['id']}"
    done = await web.patch(url, json={"status": "bought"}, headers=as_person(HUSBAND))
    assert done.json()["status"] == "bought"
    state = (await web.get("/api/state", headers=as_person(WIFE))).json()
    assert [i["status"] for i in state["items"]] == ["bought", "needed"]
    assert len(state["family"]) == 2


async def test_other_family_cannot_use_item_addresses(web, family):
    await family.say(OTHER, "/start")
    await family.tap(OTHER, "new")
    await family.voice(WIFE)
    item = (await family.items(WIFE))[0]
    for body in ({"status": "bought"}, {"text": "x"}, {"add": 1}):
        reply = await web.patch(f"/api/items/{item.id}", json=body, headers=as_person(OTHER))
        assert reply.status_code == 404
    assert (await web.get("/api/state", headers=as_person(OTHER))).json()["items"] == []
    assert (await family.items(WIFE))[0] == item


async def test_settings(web):
    prefs = {
        "group_minutes": 15,
        "daily_hour": None,
        "quiet_start": None,
        "quiet_end": None,
        "urgent_ignores_quiet": True,
        "show_names": True,
        "tell_bought": False,
    }
    reply = await web.put("/api/settings", json=prefs, headers=as_person(WIFE))
    assert reply.json() == prefs
    for bad in ({"group_minutes": 7}, {"quiet_start": 5}, {"daily_hour": 24}, {"extra": 1}):
        reply = await web.put("/api/settings", json=prefs | bad, headers=as_person(WIFE))
        assert reply.status_code == 422


async def test_webhook_needs_the_secret(web, admin):
    body = {"update_id": 900_000, "message": {}}
    header = "X-Telegram-Bot-Api-Secret-Token"
    assert (await web.post("/telegram", json=body)).status_code == 403
    assert (await web.post("/telegram", json=body, headers={header: "x"})).status_code == 403
    good = {header: "s" * 32}
    for _ in range(2):
        assert (await web.post("/telegram", json=body, headers=good)).status_code == 200
    assert (await web.post("/telegram", content=b"no", headers=good)).status_code == 400
    assert await admin.fetchval("select count(*) from jobs") == 1


async def start_login(web, family, user):
    request = (await web.post("/api/login")).json()
    token = request["link"].split("login_")[1]
    sent = await family.say(user, f"/start login_{token}")
    return request["number"], token, sent


async def test_pwa_sign_in_and_out(web, family):
    number, token, sent = await start_login(web, family, WIFE)
    offered = [
        b.text for b in next(m for n, m in sent if n == "SendMessage").reply_markup.inline_keyboard[0]
    ]
    assert str(number) in offered and len(offered) == 3
    assert (await web.post("/api/login/check")).json() == {"state": "waiting"}
    await family.tap(WIFE, f"lg:{number}:{token}")
    reply = await web.post("/api/login/check")
    assert reply.json() == {"state": "done"}
    cookie = reply.headers["set-cookie"].lower()
    assert all(part in cookie for part in ("httponly", "secure", "samesite=strict"))
    assert (await web.get("/api/state")).json()["me"] == WIFE
    # Another website cannot make changes with the cookie.
    assert (await web.post("/api/items", json={"text": "x"})).status_code == 403
    session = (await web.get("/api/sessions")).json()[0]
    assert session["here"]
    await web.delete(f"/api/sessions/{session['id']}", headers={"X-Maqadi": "1"})
    assert (await web.get("/api/state")).status_code == 401


async def test_wrong_number_ends_the_request(web, family):
    number, token, _ = await start_login(web, family, WIFE)
    await family.tap(WIFE, "lg:0:" + token)
    await family.tap(WIFE, f"lg:{number}:{token}")
    assert (await web.post("/api/login/check")).json() == {"state": "expired"}


async def test_only_the_browser_that_asked_is_signed_in(web, family):
    number, token, _ = await start_login(web, family, WIFE)
    await family.tap(WIFE, f"lg:{number}:{token}")
    web.cookies.clear()
    assert (await web.post("/api/login/check")).json() == {"state": "expired"}


async def test_removal_ends_sessions(web, family):
    number, token, _ = await start_login(web, family, WIFE)
    await family.tap(WIFE, f"lg:{number}:{token}")
    await web.post("/api/login/check")
    await family.tap(HUSBAND, f"k!:{WIFE}")
    assert (await web.get("/api/state")).status_code == 401
