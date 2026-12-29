from datetime import datetime

import pytest

from maqadi import db
from maqadi.shopping import is_question, send_reminders

from .conftest import HUSBAND, OTHER, SON, WIFE, texts
from .test_items import NIGHT, notify


def to(sent, user):
    return [m for n, m in sent if n == "SendMessage" and m.chat_id == user]


@pytest.mark.parametrize(
    "text",
    [
        "تحتاجون شي؟",
        "محتاجين شي من السوق",
        "تبون شيء من البقالة",
        "ناقصكم شي",
        "أجيب لكم شي؟",
        "هل تحتاجون أي شيء للبيت؟",
        "Do you need anything?",
    ],
)
def test_questions(text):
    assert is_question(text)


@pytest.mark.parametrize("text", ["نحتاج حليب", "تبون حليب", "شيبس", "حليب، خبز", "need milk"])
def test_items_are_not_questions(text):
    assert not is_question(text)


async def test_writing_the_question_asks_the_whole_house(family, admin):
    await family.join(HUSBAND, SON)
    sent = await family.say(HUSBAND, "تحتاجون شي؟")
    assert all("في السوق" in to(sent, person)[0].text for person in (WIFE, SON))
    assert family.ai.requests == [] and await family.items(HUSBAND) == []


async def test_voice_question(family):
    family.ai.speech = "تبون شي من السوق"
    assert to(await family.voice(HUSBAND), WIFE)


async def test_shopper_hears_at_once_even_in_quiet_hours(family, admin):
    await family.say(HUSBAND, "/ask")
    await admin.execute(
        "update users set shopping_until = $1", datetime.fromisoformat("2027-01-01T00:00:00+03:00")
    )
    await family.voice(WIFE)
    assert await admin.fetchval("select bool_and(due_at <= now()) from notify_queue")
    assert "أصناف جديدة: 2" in await notify(family, HUSBAND, NIGHT)


async def test_finishing_returns_to_normal(family, admin):
    await family.say(HUSBAND, "/ask")
    await family.tap(HUSBAND, "done")
    await family.voice(WIFE)
    assert await admin.fetchval("select bool_and(due_at > now()) from notify_queue")


async def test_no_thanks_is_told_once(family):
    question = to(await family.say(HUSBAND, "/ask"), WIFE)[0]
    data = question.reply_markup.inline_keyboard[0][0].callback_data
    await family.say(OTHER, "/start")
    assert not to(await family.tap(OTHER, data), HUSBAND)
    assert "لا، شكرًا" in to(await family.tap(WIFE, data), HUSBAND)[0].text
    assert not to(await family.tap(WIFE, data), HUSBAND)


async def remind(rig, admin):
    await admin.execute("update asks set created_at = now() - interval '6 minutes'")
    start = len(rig.telegram.sent)
    await send_reminders(rig.service, rig.bot, rig.settings)
    return {m.chat_id for _, m in rig.telegram.sent[start:]}


async def test_one_reminder_only_for_those_who_did_not_answer(family, admin):
    await family.join(HUSBAND, SON)
    await family.say(HUSBAND, "/ask")
    await family.say(SON, "حليب")
    assert await remind(family, admin) == {WIFE}
    assert await remind(family, admin) == set()


async def test_no_reminder_after_shopping_or_leaving(family, admin):
    await family.say(HUSBAND, "/ask")
    await family.tap(HUSBAND, "done")
    assert await remind(family, admin) == set()
    await family.say(HUSBAND, "/ask")
    await family.tap(HUSBAND, f"k!:{WIFE}")
    assert await remind(family, admin) == set()


async def test_asking_is_limited(family):
    for _ in range(6):
        await family.say(HUSBAND, "/ask")
    sent = await family.say(HUSBAND, "/ask")
    assert not to(sent, WIFE) and "انتظر" in texts(sent)


async def test_outsiders_cannot_ask(rig):
    assert "غير متاح" in texts(await rig.say(WIFE, "/ask"))
    assert await db.pool.fetchval("select count(*) from take_reminders()") == 0
