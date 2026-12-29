"""The Telegram bot, in Arabic. Messages are plain text, so names cannot inject formatting."""

import io
import re
import secrets
from contextlib import suppress
from decimal import Decimal
from uuid import UUID

import asyncpg
import qrcode
from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ForceReply,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from aiogram.types import InlineKeyboardButton as Button

from . import db
from .ai import AIError
from .config import Settings
from .crypto import token_hash
from .parsing import SECTIONS
from .service import Added, Row, Service, number
from .shopping import ask_house, is_question

ASK = "🛍 أنا في السوق، تحتاجون شيئًا؟"
LIST, INVITE, SETTINGS, FAMILY = "📋 القائمة", "➕ إضافة فرد", "⚙️ الإعدادات", "👨‍👩‍👧 العائلة"
MAX_ROWS = 40
PROBLEMS = {
    "invite_invalid": "هذه الدعوة غير صالحة أو انتهت. اطلب رمزًا جديدًا.",
    "already_in_family": "أنت في عائلة أخرى الآن. غادرها أولًا من «👨‍👩‍👧 العائلة».",
    "family_full": "اكتمل عدد أفراد العائلة في الخطة الحالية.",
    "not_owner": "صاحب العائلة فقط يستطيع دعوة الأفراد.",
    "not_allowed": "هذا الإجراء غير متاح لك.",
}
PRIVACY = """🔒 الخصوصية في مقاضي

• لا يرى قائمتك في التطبيق إلا أفراد عائلتك.
• لا نحفظ التسجيل الصوتي ولا نصه. يعالجهما مزوّد خارجي لتحويلهما إلى أصناف، دون اسمك أو رقمك.
• أسماء الأصناف مشفّرة في قاعدة البيانات، وتُحذف الأصناف المنتهية تلقائيًا بعد {days} يومًا.
• يبقى تسجيلك في محادثة تيليجرام حتى تحذفه. تجد زر الحذف بعد كل تسجيل.
• من يدير الخادم يستطيع تقنيًا الوصول إلى البيانات.

/export نسخة من بياناتك
/delete_me حذف حسابك"""


def keyboard(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[Button(text=text, callback_data=data) for text, data in row] for row in rows]
    )


def problem(error: asyncpg.RaiseError) -> str:
    return PROBLEMS.get(error.args[0], "تعذّر تنفيذ الطلب.")


def list_view(items: list[Row]) -> tuple[str, InlineKeyboardMarkup]:
    needed = [i for i in items if i.status == "needed"]
    if not items:
        return "القائمة فارغة ✨\nأرسل تسجيلًا صوتيًا أو اكتب ما تحتاجه.", keyboard([("🔄 تحديث", "list")])
    order = list(SECTIONS)
    items = sorted(items, key=lambda i: (i.status != "needed", order.index(i.section)))
    marks = {"needed": "⬜", "bought": "✅", "unavailable": "🚫"}
    rows = []
    for item in items[:MAX_ROWS]:
        row = [(f"{marks[item.status]} {item.label}", f"t:{item.id}")]
        if item.status == "needed":
            row.append(("غير متوفر", f"u:{item.id}"))
        rows.append(row)
    rows.append([("🔄 تحديث", "list")])
    text = f"📋 المتبقي: {len(needed)}\nاضغط الصنف عند شرائه."
    if len(items) > MAX_ROWS:
        text += f"\nتظهر أول {MAX_ROWS} من {len(items)}."
    return text, keyboard(*rows)


def settings_view(s: dict) -> tuple[str, InlineKeyboardMarkup]:
    def yes(value):
        return "نعم" if value else "لا"

    if s["daily_hour"] is not None:
        when = f"مرة يوميًا، الساعة {s['daily_hour']}:00"
    elif s["group_minutes"]:
        when = f"مجمّعة كل {s['group_minutes']} دقيقة"
    else:
        when = "فورًا"
    quiet = "لا" if s["quiet_start"] is None else f"{s['quiet_start']}:00 – {s['quiet_end']}:00"
    return "⚙️ إعدادات التنبيهات\nاضغط أي سطر لتغييره.", keyboard(
        [(f"🔔 التنبيهات: {when}", "s:when")],
        [(f"🌙 ساعات الهدوء: {quiet}", "s:quiet")],
        [(f"🔴 العاجل يتجاوز الهدوء: {yes(s['urgent_ignores_quiet'])}", "s:urgent")],
        [(f"👁 إظهار أسماء الأصناف: {yes(s['show_names'])}", "s:names")],
        [(f"✅ أخبرني عند الشراء: {yes(s['tell_bought'])}", "s:bought")],
    )


def added_view(result: Added, voice_message: int | None = None):
    lines, rows = [], []
    if result.added:
        lines.append(f"✅ أضفت {len(result.added)}. اضغط ✏️ للتصحيح:")
        for item in result.added[:MAX_ROWS]:
            rows.append([(item.label, f"e:{item.id}"), ("✏️", f"e:{item.id}"), ("🗑", f"r:{item.id}")])
    for item, extra in result.duplicates[:10]:
        lines.append(f"• «{item.label}» موجود في القائمة.")
        rows.append([(f"زد {item.name} بمقدار {number(extra)}", f"d:{item.id}:{number(extra)}")])
    if not lines:
        lines.append("لم أجد أصنافًا للشراء. جرّب مثلًا: حليب اثنين، خبز، كيلو طماطم.")
    if voice_message:
        rows.append([("🎙 احذف التسجيل من المحادثة", f"v:{voice_message}")])
    return "\n".join(lines), keyboard(*rows) if rows else None


async def redraw(message: Message | None, text: str, markup=None) -> None:
    """Editing fails harmlessly when nothing changed or the message is too old."""
    if isinstance(message, Message):
        with suppress(TelegramAPIError):
            await message.edit_text(text, reply_markup=markup)


def build(settings: Settings, service: Service) -> Dispatcher:
    router = Router()
    router.message.filter(F.chat.type == "private")
    dispatcher = Dispatcher()

    def main_keyboard() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            resize_keyboard=True,
            keyboard=[
                [KeyboardButton(text=LIST)],
                [KeyboardButton(text=ASK)],
                [
                    KeyboardButton(text=INVITE),
                    KeyboardButton(text=FAMILY),
                    KeyboardButton(text=SETTINGS),
                ],
            ],
        )

    async def in_family(user_id: int) -> bool:
        async with db.as_user(user_id) as con:
            return await con.fetchval("select my_family()") is not None

    @router.message.outer_middleware()
    @router.callback_query.outer_middleware()
    async def known_user(handler, event, data):
        user = event.from_user
        if user is None or user.is_bot:
            return None
        await service.save_user(user.id, user.full_name)
        if not await service.allow(user.id, "message", settings.messages_per_minute, "minute"):
            if isinstance(event, CallbackQuery):
                await event.answer("طلبات كثيرة. انتظر دقيقة.")
            return None
        try:
            return await handler(event, data)
        except asyncpg.RaiseError as error:
            if isinstance(event, CallbackQuery):
                await event.answer(problem(error), show_alert=True)
            else:
                await event.answer(problem(error))
        except asyncpg.InsufficientPrivilegeError:
            return None

    # Starting and joining ----------------------------------------------------

    @router.message(CommandStart())
    async def start(message: Message, command: CommandObject):
        user = message.from_user
        code = command.args or ""
        if code.startswith("login_"):
            return await show_login(message, code.removeprefix("login_"))
        if code:
            async with db.as_user(user.id) as con:
                inviter = await con.fetchval(
                    "select preview_invite($1, $2)", token_hash(code), user.username
                )
            return await message.answer(
                f"👋 {inviter} يدعوك إلى قائمة مشتريات العائلة.\n"
                "إذا قبلت، سترى القائمة وتستطيع الإضافة والشراء.",
                reply_markup=keyboard([("✅ أقبل", f"ia:{code}"), ("لا، شكرًا", "in")]),
            )
        if await in_family(user.id):
            return await message.answer(
                "أهلًا بك في مقاضي 🛒\nأرسل تسجيلًا صوتيًا أو اكتب ما تحتاجه.",
                reply_markup=main_keyboard(),
            )
        if user.id in settings.owner_ids:
            return await message.answer(
                "أهلًا بك في مقاضي 🛒\nأنشئ قائمة عائلتك لتبدأ.",
                reply_markup=keyboard([("إنشاء قائمة العائلة", "new")]),
            )
        await message.answer(
            "أهلًا بك في مقاضي 🛒\nتحتاج إلى دعوة من عائلتك. اطلب منهم رمز QR أو الرابط.\n\n"
            f"رقمك في تيليجرام: {user.id}"
        )

    @router.callback_query(F.data == "new")
    async def new_family(query: CallbackQuery):
        if query.from_user.id not in settings.owner_ids:
            return await query.answer(PROBLEMS["not_allowed"], show_alert=True)
        async with db.as_user(query.from_user.id) as con:
            await con.execute("select create_family()")
        await query.answer()
        await query.message.answer(
            "تم إنشاء القائمة ✅\nاضغط «➕ إضافة فرد» لدعوة عائلتك.", reply_markup=main_keyboard()
        )

    @router.message(F.text == INVITE)
    @router.message(Command("invite"))
    async def invite(message: Message, bot: Bot, command: CommandObject | None = None):
        username = (command.args or "").strip().lstrip("@") if command else ""
        if username and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", username):
            return await message.answer("اكتبها هكذا: /invite @username")
        code = secrets.token_urlsafe(32)
        async with db.as_user(message.from_user.id) as con:
            await con.execute("select create_invite($1, $2)", token_hash(code), username)
        link = f"https://t.me/{(await bot.me()).username}?start={code}"
        picture = io.BytesIO()
        qrcode.make(link, border=3).save(picture, format="PNG")
        who = f"مخصصة لـ @{username} فقط.\n" if username else ""
        await message.answer_photo(
            BufferedInputFile(picture.getvalue(), "maqadi-invite.png"),
            caption=f"امسح الرمز أو شارك الرابط:\n{link}\n\n{who}"
            "تُستخدم مرة واحدة وتنتهي بعد 10 دقائق. سأطلب تأكيدك قبل إضافة أي شخص.\n"
            "لدعوة شخص محدد: /invite @username",
        )

    @router.callback_query(F.data == "in")
    async def decline(query: CallbackQuery):
        await query.answer()
        await redraw(query.message, "لم تنضم. لم نشارك أي شيء.")

    @router.callback_query(F.data.startswith("ia:"))
    async def accept(query: CallbackQuery, bot: Bot):
        user = query.from_user
        async with db.as_user(user.id) as con:
            row = await con.fetchrow(
                "select * from accept_invite($1, $2)", token_hash(query.data[3:]), user.username
            )
        await query.answer()
        await redraw(query.message, "⏳ وصل طلبك. ننتظر تأكيد صاحب العائلة.")
        handle = f"@{user.username}" if user.username else "بدون معرّف"
        await bot.send_message(
            row["owner_id"],
            f"👤 {user.full_name[:80]} ({handle}) يريد الانضمام إلى عائلتك.\n"
            "أكّد فقط إذا كنت تعرف هذا الشخص.",
            reply_markup=keyboard(
                [
                    ("✅ أؤكد", f"ic:{row['invite_id']}"),
                    ("❌ أرفض", f"ir:{row['invite_id']}"),
                ]
            ),
        )

    @router.callback_query(F.data.regexp(r"^i[cr]:"))
    async def answer_invite(query: CallbackQuery, bot: Bot):
        yes = query.data[1] == "c"
        async with db.as_user(query.from_user.id) as con:
            person = await con.fetchval("select answer_invite($1, $2)", UUID(query.data[3:]), yes)
        await query.answer()
        await redraw(query.message, "✅ تمت الإضافة. أنتما مرتبطان الآن." if yes else "تم الرفض.")
        with suppress(TelegramAPIError):
            await bot.send_message(
                person,
                "🎉 انضممت إلى العائلة.\nأرسل تسجيلًا صوتيًا أو اكتب ما تحتاجه."
                if yes
                else "لم يتم تأكيد طلبك.",
                reply_markup=main_keyboard() if yes else None,
            )

    @router.message(F.text == FAMILY)
    @router.message(Command("family"))
    async def family(message: Message):
        me = message.from_user.id
        async with db.as_user(me) as con:
            people = await service.family(con)
        if not people:
            return await message.answer("لست في عائلة بعد. أرسل /start")
        owner = any(p["id"] == me and p["role"] == "owner" for p in people)
        lines = [f"• {p['name']}" + (" (صاحب العائلة)" if p["role"] == "owner" else "") for p in people]
        rows = [[(f"إزالة {p['name']}", f"k?:{p['id']}")] for p in people if owner and p["id"] != me]
        if not owner:
            rows = [[("مغادرة العائلة", f"k?:{me}")]]
        await message.answer("👨‍👩‍👧 العائلة\n" + "\n".join(lines), reply_markup=keyboard(*rows))

    @router.callback_query(F.data.startswith("k?:"))
    async def ask_remove(query: CallbackQuery):
        await query.answer()
        await redraw(
            query.message,
            "هل أنت متأكد؟ ينتهي الوصول إلى القائمة فورًا.",
            keyboard([("نعم، متأكد", f"k!:{query.data[3:]}"), ("إلغاء", "x")]),
        )

    @router.callback_query(F.data.startswith("k!:"))
    async def remove(query: CallbackQuery, bot: Bot):
        person = int(query.data[3:])
        async with db.as_user(query.from_user.id) as con:
            await con.execute("select remove_member($1)", person)
        await query.answer()
        await redraw(query.message, "تم.")
        if person != query.from_user.id:
            with suppress(TelegramAPIError):
                await bot.send_message(person, "لم تعد في قائمة العائلة.")

    @router.callback_query(F.data == "x")
    async def cancel(query: CallbackQuery):
        await query.answer()
        await redraw(query.message, "أُلغي.")

    # Signing in to the optional PWA --------------------------------------------

    async def show_login(message: Message, token: str):
        if not await in_family(message.from_user.id):
            return await message.answer("انضم إلى عائلتك أولًا. أرسل /start")
        row = await db.pool.fetchrow(
            "select * from login_requests where token_hash = $1 and expires_at > now() "
            "and user_id is null",
            token_hash(token),
        )
        if row is None:
            return await message.answer("انتهى طلب الدخول. ابدأ من جديد في التطبيق.")
        await message.answer(
            f"🔐 طلب دخول من: {row['device']}\n\nاختر الرقم الظاهر على شاشة جهازك.\n"
            "إذا لم تطلب الدخول بنفسك، اضغط «ليس أنا».",
            reply_markup=keyboard(
                [(str(n), f"lg:{n}:{token}") for n in row["choices"]],
                [("ليس أنا", f"lg:0:{token}")],
            ),
        )

    @router.callback_query(F.data.startswith("lg:"))
    async def login(query: CallbackQuery):
        _, chosen, token = query.data.split(":", 2)
        ok = await db.pool.fetchval(
            "update login_requests set user_id = $2 where token_hash = $1 and number = $3 "
            "and user_id is null and expires_at > now() returning true",
            token_hash(token),
            query.from_user.id,
            int(chosen),
        )
        if not ok:  # one wrong answer ends the request
            await db.pool.execute(
                "delete from login_requests where token_hash = $1 and user_id is null",
                token_hash(token),
            )
        await query.answer()
        await redraw(query.message, "✅ تم الدخول. ارجع إلى التطبيق." if ok else "❌ أُلغي طلب الدخول.")

    # The list ------------------------------------------------------------------

    async def current_list(user_id: int):
        async with db.as_user(user_id) as con:
            if await service.list_id(con) is None:
                return "لست في عائلة بعد. أرسل /start", None
            return list_view(await service.items(con))

    @router.message(F.text == LIST)
    @router.message(Command("list"))
    async def show_list(message: Message):
        text, markup = await current_list(message.from_user.id)
        if settings.public_url and markup:
            markup.inline_keyboard.append(
                [Button(text="📱 افتح القائمة الكاملة", web_app=WebAppInfo(url=settings.public_url))]
            )
        await message.answer(text, reply_markup=markup)

    @router.callback_query(F.data == "list")
    @router.callback_query(F.data.regexp(r"^[tu]:"))
    async def tick(query: CallbackQuery):
        note = None
        if query.data != "list":
            action, item_id = query.data[0], UUID(query.data[2:])
            async with db.as_user(query.from_user.id) as con:
                row = await service.item(con, item_id)
            if row is None:
                note = "هذا الصنف لم يعد متاحًا."
            else:
                target = (
                    "unavailable"
                    if action == "u"
                    else ("bought" if row.status == "needed" else "needed")
                )
                await service.set_status(query.from_user.id, item_id, target)
        await query.answer(note)
        await redraw(query.message, *await current_list(query.from_user.id))

    @router.callback_query(F.data.startswith("r:"))
    async def remove_item(query: CallbackQuery):
        row = await service.set_status(query.from_user.id, UUID(query.data[2:]), "removed")
        await query.answer("حُذف الصنف" if row else "هذا الصنف لم يعد متاحًا.")
        if isinstance(query.message, Message) and query.message.reply_markup:
            rows = [
                r
                for r in query.message.reply_markup.inline_keyboard
                if not any(b.callback_data == query.data for b in r)
            ]
            with suppress(TelegramAPIError):
                await query.message.edit_reply_markup(
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
                )

    @router.callback_query(F.data.startswith("e:"))
    async def edit_item(query: CallbackQuery):
        item_id = UUID(query.data[2:])
        async with db.as_user(query.from_user.id) as con:
            row = await service.item(con, item_id)
            if row and row.status == "needed":
                await con.execute(
                    "update users set editing_item = $2, editing_until = now() + interval '10 minutes' "
                    "where id = $1",
                    query.from_user.id,
                    item_id,
                )
        if not row or row.status != "needed":
            return await query.answer("هذا الصنف لم يعد متاحًا.")
        await query.answer()
        await query.message.answer(
            f"اكتب التصحيح بدل «{row.label}»:", reply_markup=ForceReply(selective=True)
        )

    @router.callback_query(F.data.startswith("d:"))
    async def increase(query: CallbackQuery):
        _, item_id, extra = query.data.split(":")
        amount = Decimal(extra)
        row = None
        if amount.is_finite() and 0 < amount <= 10000:
            row = await service.increase(query.from_user.id, UUID(item_id), amount)
        await query.answer()
        await redraw(query.message, f"✅ {row.label}" if row else "هذا الصنف لم يعد متاحًا.")

    # Shopping now ------------------------------------------------------------------

    async def ask(message: Message, bot: Bot):
        count = await ask_house(service, bot, settings, message.from_user.id)
        if count is None:
            return await message.answer("سألتهم عدة مرات. انتظر قليلًا.")
        if count == 0:
            return await message.answer("لا يوجد أحد في عائلتك بعد. اضغط «➕ إضافة فرد».")
        await message.answer(
            "سألت العائلة ✅\nخلال الساعة القادمة تصلك الأصناف الجديدة فورًا.",
            reply_markup=keyboard([("✅ انتهيت من التسوق", "done")], [("📋 افتح القائمة", "list")]),
        )

    @router.message(F.text == ASK)
    @router.message(Command("ask"))
    async def ask_button(message: Message, bot: Bot):
        await ask(message, bot)

    @router.callback_query(F.data.startswith("no:"))
    async def nothing_needed(query: CallbackQuery, bot: Bot):
        async with db.as_user(query.from_user.id) as con:
            shopper = await con.fetchval("select answer_ask($1)", UUID(query.data[3:]))
        await query.answer("وصل ردك" if shopper else "انتهى هذا السؤال")
        await redraw(query.message, "👍 لا تحتاج شيئًا الآن.")
        if shopper:
            with suppress(TelegramAPIError):
                await bot.send_message(shopper, f"{query.from_user.full_name[:80]}: لا، شكرًا 👍")

    @router.callback_query(F.data == "done")
    async def finished(query: CallbackQuery):
        async with db.as_user(query.from_user.id) as con:
            await con.execute("select finish_shopping()")
        await query.answer()
        await redraw(query.message, "انتهى التسوق. عادت التنبيهات إلى إعداداتك المعتادة.")

    # Settings and privacy --------------------------------------------------------

    @router.message(F.text == SETTINGS)
    @router.message(Command("settings"))
    async def show_settings(message: Message):
        async with db.as_user(message.from_user.id) as con:
            text, markup = settings_view(await service.settings(con, message.from_user.id))
        await message.answer(text, reply_markup=markup)

    @router.callback_query(F.data.startswith("s:"))
    async def change_setting(query: CallbackQuery):
        user_id = query.from_user.id
        async with db.as_user(user_id) as con:
            now = await service.settings(con, user_id)
        toggles = {"urgent": "urgent_ignores_quiet", "names": "show_names", "bought": "tell_bought"}
        what = query.data[2:]
        if what in toggles:
            changes = {toggles[what]: not now[toggles[what]]}
        elif what == "when":
            steps = [(0, None), (5, None), (15, None), (30, None), (60, None), (5, 12), (5, 17)]
            here = (now["group_minutes"], now["daily_hour"])
            i = steps.index(here) if here in steps else -1
            minutes, hour = steps[(i + 1) % len(steps)]
            changes = {"group_minutes": minutes, "daily_hour": hour}
        else:
            steps = [(23, 7), (22, 6), (0, 8), (None, None)]
            here = (now["quiet_start"], now["quiet_end"])
            i = steps.index(here) if here in steps else -1
            begin, end = steps[(i + 1) % len(steps)]
            changes = {"quiet_start": begin, "quiet_end": end}
        new = await service.save_settings(user_id, changes)
        await query.answer("تم الحفظ")
        await redraw(query.message, *settings_view(new))

    @router.message(Command("privacy"))
    async def privacy(message: Message):
        await message.answer(PRIVACY.format(days=settings.item_days))

    @router.message(Command("export"))
    async def export(message: Message):
        data = await service.export(message.from_user.id)
        await message.answer_document(BufferedInputFile(data.encode(), "maqadi-data.json"))

    @router.message(Command("delete_me"))
    async def ask_delete(message: Message):
        await message.answer(
            "سيُحذف حسابك نهائيًا.\nإذا كنت صاحب العائلة، تُحذف العائلة وقائمتها للجميع.\nلا يمكن التراجع.",
            reply_markup=keyboard([("احذف نهائيًا", "delete!"), ("إلغاء", "x")]),
        )

    @router.callback_query(F.data == "delete!")
    async def delete(query: CallbackQuery):
        async with db.as_user(query.from_user.id) as con:
            await con.execute("select delete_me()")
        await query.answer()
        await redraw(query.message, "حُذف حسابك وبياناتك.")

    # Adding items ------------------------------------------------------------------

    @router.callback_query(F.data.startswith("v:"))
    async def delete_voice(query: CallbackQuery, bot: Bot):
        try:
            await bot.delete_message(query.from_user.id, int(query.data[2:]))
            await query.answer("حُذف التسجيل من المحادثة")
        except TelegramAPIError:
            await query.answer("تعذّر الحذف. احذفه من المحادثة بنفسك.", show_alert=True)

    @router.message(F.voice)
    async def voice(message: Message, bot: Bot, job_id: int | None = None):
        user_id = message.from_user.id
        if not await in_family(user_id):
            return await message.answer("انضم إلى عائلتك أولًا. أرسل /start")
        if not settings.openrouter_api_key:
            return await message.answer("الصوت غير مفعّل بعد. اكتب ما تحتاجه.")
        if message.voice.duration > settings.max_voice_seconds:
            return await message.answer(
                f"التسجيل طويل. الحد {settings.max_voice_seconds} ثانية، قسّمه إلى جزأين."
            )
        if not await service.allow(user_id, "voice", settings.voice_per_day, "day"):
            return await message.answer("وصلت إلى حد التسجيلات اليوم. تستطيع الكتابة.")
        with suppress(TelegramAPIError):
            await bot.send_chat_action(user_id, "typing")
        audio = await bot.download(message.voice, destination=io.BytesIO())
        try:
            text = await service.ai.transcribe(audio.getvalue())
        except AIError:
            return await message.answer("لم أستطع فهم التسجيل. أعد المحاولة أو اكتب ما تحتاجه.")
        finally:
            audio.close()
        if is_question(text):
            return await ask(message, bot)
        result = await service.add(user_id, await service.understand(text), job_id)
        text, markup = added_view(result, message.message_id)
        await message.answer(text, reply_markup=markup)

    @router.message(F.text)
    async def text(message: Message, bot: Bot, job_id: int | None = None):
        user_id = message.from_user.id
        if message.text.startswith("/"):
            return await message.answer("لا أعرف هذا الأمر. جرّب /list أو /settings أو /privacy")
        if not await in_family(user_id):
            return await message.answer("انضم إلى عائلتك أولًا. أرسل /start")
        async with db.as_user(user_id) as con:
            editing = await con.fetchval(
                "select editing_item from users where id = $1 and editing_until > now()", user_id
            )
        if not editing and is_question(message.text):
            return await ask(message, bot)
        found = await service.understand(message.text)
        if editing and found:
            row = await service.replace(user_id, editing, found[0])
            async with db.as_user(user_id) as con:
                await con.execute("update users set editing_item = null where id = $1", user_id)
            return await message.answer(
                f"✅ {row.label}" if row else "هذا الصنف لم يعد متاحًا.",
                reply_markup=main_keyboard(),
            )
        reply, markup = added_view(await service.add(user_id, found, job_id))
        await message.answer(reply, reply_markup=markup)

    @router.message()
    async def other(message: Message):
        await message.answer("أرسل تسجيلًا صوتيًا أو نصًا فقط.")

    dispatcher.include_router(router)
    return dispatcher
