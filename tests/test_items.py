import base64
import logging
from datetime import datetime
from decimal import Decimal

import pytest

from maqadi import db, worker
from maqadi.parsing import Item, normalise, read_simply

from .conftest import HUSBAND, WIFE, texts


async def test_voice_becomes_items(family):
    sent = await family.voice(WIFE)
    assert "أضفت 2" in texts(sent)
    items = await family.items(HUSBAND)
    assert [(i.name, i.quantity, i.uncertain) for i in items] == [
        ("حليب", Decimal(2), False),
        ("خبز", None, True),
    ]
    assert items[0].label == "حليب × 2" and items[1].label == "خبز ؟"


async def test_ai_gets_no_identity_and_must_keep_nothing(family):
    await family.voice(WIFE)
    (speech_path, speech), (_, chat) = family.ai.requests
    assert speech_path == "/api/v1/audio/transcriptions"
    assert speech["model"] == "elevenlabs/scribe-v3"
    assert base64.b64decode(speech["input_audio"]["data"]) == b"OggS-secret-audio"
    assert speech["provider"] == {"zdr": True}
    assert chat["provider"]["zdr"] and chat["provider"]["data_collection"] == "deny"
    everything = str(family.ai.requests)
    for private in (str(WIFE), str(HUSBAND), "Noura", "noura"):
        assert private not in everything


async def test_backup_speech_model(family):
    family.ai.refuse_models = {"elevenlabs/scribe-v3"}
    assert "أضفت 2" in texts(await family.voice(WIFE))
    used = [body["model"] for path, body in family.ai.requests if "audio" in path]
    assert used == ["elevenlabs/scribe-v3"] * 2 + [family.settings.stt_backup_model]


async def test_no_audio_or_text_is_left_behind(family, admin, caplog):
    caplog.set_level(logging.DEBUG)
    for broken in (False, True):
        family.ai.refuse_models = (
            {"elevenlabs/scribe-v3", family.settings.stt_backup_model} if broken else set()
        )
        sent = await family.voice(WIFE)
    assert "لم أستطع" in texts(sent)
    assert await admin.fetchval("select count(*) from jobs") == 0
    for secret in ("حليب", "خبز", "OggS-secret-audio"):
        assert secret not in caplog.text


async def test_queued_messages_are_encrypted(family, admin):
    await worker.enqueue(family.service, '{"text": "secret words"}', 999999)
    assert b"secret words" not in await admin.fetchval("select payload from jobs")


async def test_same_message_twice_adds_once(family):
    await family.voice(WIFE, update_id=777)
    await family.voice(WIFE, update_id=777)
    assert len(await family.items(WIFE)) == 2


async def test_retry_after_a_crash_adds_once(family):
    found = [Item(name="حليب")]
    await family.service.add(WIFE, found, job_id=42)
    again = await family.service.add(WIFE, found, job_id=42)
    assert len(again.added) == 1 and not again.duplicates
    assert len(await family.items(WIFE)) == 1


async def test_typing_still_works_without_ai(family):
    family.ai.text_down = True
    await family.say(WIFE, "حليب ٢\nكيلو طماطم، خبز")
    assert [i.label for i in await family.items(HUSBAND)] == ["حليب × 2", "طماطم 1 كجم", "خبز"]


async def test_duplicates_ask_before_adding(family):
    await family.voice(WIFE)
    family.ai.items = [dict(family.ai.items[0], name="الحليب", quantity=3)]
    sent = await family.say(HUSBAND, "الحليب ٣")
    assert "موجود" in texts(sent)
    button = next(m for n, m in sent if n == "SendMessage").reply_markup.inline_keyboard[0][0]
    await family.tap(HUSBAND, button.callback_data)
    items = await family.items(WIFE)
    assert len(items) == 2 and items[0].quantity == 5


async def test_ticking(family):
    await family.voice(WIFE)
    milk, bread = await family.items(HUSBAND)
    await family.tap(HUSBAND, f"t:{milk.id}")
    await family.tap(HUSBAND, f"u:{bread.id}")
    assert {i.name: i.status for i in await family.items(WIFE)} == {
        "حليب": "bought",
        "خبز": "unavailable",
    }
    await family.tap(HUSBAND, f"t:{milk.id}")
    assert (await family.items(WIFE))[0].status == "needed"


async def test_same_tick_from_two_people_does_not_conflict(family):
    await family.voice(WIFE)
    milk = (await family.items(HUSBAND))[0]
    for user in (HUSBAND, WIFE, HUSBAND):
        row = await family.service.set_status(user, milk.id, "bought")
        assert row.status == "bought"


async def test_correction(family):
    await family.voice(WIFE)
    bread = (await family.items(WIFE))[1]
    await family.tap(WIFE, f"e:{bread.id}")
    family.ai.items = [dict(family.ai.items[1], name="خس", uncertain=False)]
    await family.say(WIFE, "خس")
    items = await family.items(WIFE)
    assert len(items) == 2 and items[1].label == "خس"


async def test_long_voice_and_daily_limit(family):
    assert "طويل" in texts(await family.voice(WIFE, seconds=500))
    family.settings.voice_per_day = 1
    await family.voice(WIFE)
    assert "حد التسجيلات" in texts(await family.voice(WIFE))


async def test_bad_ai_items_are_dropped(family):
    good = family.ai.items[0]
    family.ai.items = [good, dict(good, name=""), dict(good, section="hack"), {"x": 1}]
    await family.say(WIFE, "x")
    assert len(await family.items(WIFE)) == 1


async def test_outsiders_never_reach_the_ai(rig):
    await rig.voice(WIFE)
    await rig.say(WIFE, "حليب")
    assert rig.ai.requests == []


async def test_export_has_only_own_items(family):
    await family.voice(WIFE)
    assert "حليب" in await family.service.export(WIFE)
    assert "حليب" not in await family.service.export(HUSBAND)


async def test_every_menu_screen_answers(family):
    for text in (
        "📋 القائمة",
        "👨‍👩‍👧 العائلة",
        "⚙️ الإعدادات",
        "/privacy",
        "/export",
        "/delete_me",
        "/start",
        "/unknown",
    ):
        sent = await family.say(HUSBAND, text)
        assert [n for n, _ in sent if n.startswith("Send")], text
    async with db.as_user(HUSBAND) as con:
        before = await family.service.settings(con, HUSBAND)
    for name in ("when", "quiet", "urgent", "names", "bought"):
        await family.tap(HUSBAND, f"s:{name}")
    async with db.as_user(HUSBAND) as con:
        after = await family.service.settings(con, HUSBAND)
    assert before["show_names"] is False and after["show_names"] is True
    assert after["group_minutes"] == 15 and after["quiet_start"] == 22


# Notifications --------------------------------------------------------------------------

NOON = datetime.fromisoformat("2026-12-29T12:00:00+03:00")
NIGHT = datetime.fromisoformat("2026-12-29T23:30:00+03:00")


async def notify(rig, user, now=NOON):
    start = len(rig.telegram.sent)
    await worker.notify_person(rig.service, rig.bot, rig.settings, user, now)
    return texts(rig.telegram.sent[start:])


async def test_items_are_grouped_and_names_hidden(family, admin):
    await family.voice(WIFE)
    waits = await admin.fetch("select user_id, due_at - now() as wait from notify_queue")
    assert {w["user_id"] for w in waits} == {HUSBAND}  # never the sender
    assert all(280 < w["wait"].total_seconds() <= 300 for w in waits)
    text = await notify(family, HUSBAND)
    assert "أصناف جديدة: 2" in text and "حليب" not in text
    assert await notify(family, HUSBAND) == ""


async def test_removed_items_are_not_announced(family):
    await family.voice(WIFE)
    for item in await family.items(WIFE):
        await family.tap(WIFE, f"r:{item.id}")
    assert await notify(family, HUSBAND) == ""


async def test_sender_hears_what_was_bought(family):
    await family.voice(WIFE)
    await family.tap(HUSBAND, f"t:{(await family.items(HUSBAND))[0].id}")
    assert "تم شراء: 1" in await notify(family, WIFE)


async def test_quiet_hours_postpone(family, admin):
    await family.voice(WIFE)
    assert await notify(family, HUSBAND, NIGHT) == ""
    due = await admin.fetchval("select max(due_at) from notify_queue")
    assert due == datetime.fromisoformat("2026-12-30T07:00:00+03:00")


async def test_urgent_is_due_immediately(family, admin):
    family.ai.items[0]["urgent"] = True
    await family.voice(WIFE)
    assert await admin.fetchval("select min(due_at) <= now() from notify_queue")
    assert "عاجل" in await notify(family, HUSBAND)


BASE = {"quiet_start": 23, "quiet_end": 7, "daily_hour": None, "urgent_ignores_quiet": False}


@pytest.mark.parametrize(
    ("hour", "changes", "urgent", "expected"),
    [
        (12, {}, False, "29 12"),
        (23, {}, False, "30 07"),
        (3, {}, False, "29 07"),
        (23, {}, True, "30 07"),
        (23, {"urgent_ignores_quiet": True}, True, "29 23"),
        (12, {"quiet_start": None, "quiet_end": None}, False, "29 12"),
        (12, {"daily_hour": 17}, False, "29 17"),
        (18, {"daily_hour": 17}, False, "30 17"),
        (17, {"daily_hour": 17}, False, "29 17"),
        (12, {"daily_hour": 17}, True, "29 12"),
        (13, {"quiet_start": 13, "quiet_end": 15}, False, "29 15"),
    ],
)
def test_send_time(hour, changes, urgent, expected):
    got = worker.send_time(NOON.replace(hour=hour), BASE | changes, urgent)
    assert got.strftime("%d %H") == expected


async def test_old_data_is_deleted(family, admin):
    await family.voice(WIFE)
    milk = (await family.items(WIFE))[0]
    await family.tap(HUSBAND, f"t:{milk.id}")
    await admin.execute(
        "update items set closed_at = now() - interval '91 days' where closed_at is not null"
    )
    await db.pool.execute("select cleanup(90)")
    assert await admin.fetchval("select count(*) from items") == 1


# Reading text ----------------------------------------------------------------------------


def test_arabic_spellings_match():
    assert normalise("الحَليب") == normalise("حليب")
    assert normalise("جبنة") == normalise("الجبنه")
    assert normalise("خبز") != normalise("خس")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("حليب", [("حليب", None, None)]),
        ("3 بيض", [("بيض", 3, None)]),
        ("ماء x2", [("ماء", 2, None)]),
        ("2 كيلو رز", [("رز", 2, "كجم")]),
        ("كيلو تمر", [("تمر", 1, "كجم")]),
        ("\n ,, ", []),
    ],
)
def test_simple_reader(text, expected):
    assert [(i.name, i.quantity, i.unit) for i in read_simply(text)] == expected


def test_item_limits():
    assert Item(name="a", quantity=10**9).quantity is None
    assert Item(name="a", quantity=-1).quantity is None
    assert Item(name=" a\n\u202e b ").name == "a b"
