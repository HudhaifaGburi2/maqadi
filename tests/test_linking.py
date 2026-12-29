from maqadi import db

from .conftest import HUSBAND, OTHER, SON, STRANGER, WIFE, texts


async def members(user_id):
    async with db.as_user(user_id) as con:
        return {r["user_id"] for r in await con.fetch("select user_id from family_members")}


async def test_two_people_link_both_ways(family):
    assert await members(HUSBAND) == await members(WIFE) == {HUSBAND, WIFE}
    await family.say(WIFE, "حليب")
    await family.say(HUSBAND, "خبز")
    assert len(await family.items(WIFE)) == len(await family.items(HUSBAND)) == 2


async def test_only_listed_owners_can_create_a_family(rig):
    assert str(STRANGER) in texts(await rig.say(STRANGER, "/start"))
    await rig.tap(STRANGER, "new")
    assert await members(STRANGER) == set()


async def test_accepting_is_not_enough_without_owner_confirmation(family):
    code = await family.invite_code(HUSBAND)
    await family.tap(STRANGER, f"ia:{code}")
    assert await members(HUSBAND) == {HUSBAND, WIFE}
    assert await family.items(STRANGER) == []


async def test_only_the_owner_can_confirm(family):
    code = await family.invite_code(HUSBAND)
    sent = await family.tap(STRANGER, f"ia:{code}")
    confirm = next(m for n, m in sent if n == "SendMessage").reply_markup.inline_keyboard[0][0]
    await family.tap(STRANGER, confirm.callback_data)
    await family.tap(WIFE, confirm.callback_data)
    assert await members(HUSBAND) == {HUSBAND, WIFE}


async def test_invite_works_once(family):
    code = await family.invite_code(HUSBAND)
    await family.tap(SON, f"ia:{code}")
    assert "غير صالحة" in texts(await family.say(STRANGER, f"/start {code}"))


async def test_expired_invite_is_refused(family, admin):
    code = await family.invite_code(HUSBAND)
    await admin.execute("update invites set expires_at = now() - interval '1 second'")
    assert "غير صالحة" in texts(await family.say(SON, f"/start {code}"))
    await family.tap(SON, f"ia:{code}")
    assert await admin.fetchval("select count(*) from invites where status = 'accepted'") == 0


async def test_reserved_invite_only_works_for_that_username(family):
    code = await family.invite_code(HUSBAND, "@Omar")
    assert "غير صالحة" in texts(await family.say(STRANGER, f"/start {code}"))
    assert "يدعوك" in texts(await family.say(SON, f"/start {code}", username="omar"))


async def test_a_new_invite_cancels_the_last_one(family):
    old = await family.invite_code(HUSBAND)
    await family.invite_code(HUSBAND)
    assert "غير صالحة" in texts(await family.say(SON, f"/start {old}"))


async def test_family_is_limited_to_three(family):
    await family.join(HUSBAND, SON)
    assert await members(HUSBAND) == {HUSBAND, WIFE, SON}
    assert "اكتمل" in texts(await family.say(HUSBAND, "/invite"))


async def test_members_cannot_invite(family):
    assert "صاحب العائلة فقط" in texts(await family.say(WIFE, "/invite"))


async def test_codes_are_not_stored(family, admin):
    code = await family.invite_code(HUSBAND)
    assert code not in str(await admin.fetch("select * from invites"))


async def test_removed_member_loses_access_at_once(family):
    await family.say(WIFE, "حليب")
    item = (await family.items(WIFE))[0]
    await family.tap(HUSBAND, f"k!:{WIFE}")
    assert await family.items(WIFE) == []
    await family.tap(WIFE, f"t:{item.id}")
    left = await family.items(HUSBAND)
    assert left[0].status == "needed" and left[0].added_by is None


async def test_members_cannot_remove_others_and_owner_cannot_be_removed(family):
    await family.join(HUSBAND, SON)
    await family.tap(WIFE, f"k!:{SON}")
    await family.tap(WIFE, f"k!:{HUSBAND}")
    await family.tap(HUSBAND, f"k!:{HUSBAND}")
    assert await members(HUSBAND) == {HUSBAND, WIFE, SON}
    await family.tap(WIFE, f"k!:{WIFE}")
    assert await members(HUSBAND) == {HUSBAND, SON}


async def test_deleting_the_owner_deletes_everything(family, admin):
    await family.say(WIFE, "حليب")
    await family.tap(HUSBAND, f"t:{(await family.items(HUSBAND))[0].id}")
    family.ai.text_down = True
    await family.say(HUSBAND, "زيت")
    await family.tap(HUSBAND, "delete!")
    for table in ("families", "family_members", "lists", "items", "notify_queue"):
        assert await admin.fetchval(f"select count(*) from {table}") == 0
    assert await admin.fetchval("select count(*) from users where id = $1", HUSBAND) == 0
    assert await members(OTHER) == set()


async def test_deleting_a_member_keeps_the_list(family, admin):
    await family.say(WIFE, "حليب")
    await family.tap(WIFE, "delete!")
    assert [i.added_by for i in await family.items(HUSBAND)] == [None, None]
    assert await members(HUSBAND) == {HUSBAND}
