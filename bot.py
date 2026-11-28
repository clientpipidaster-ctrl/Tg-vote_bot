import os
import asyncio
import logging
import random
import aiosqlite
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from aiogram.exceptions import TelegramBadRequest

# ================= НАСТРОЙКИ ИЗ ПЕРЕМЕННЫХ ОКРУЖЕНИЯ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "ВСТАВЬТЕ_ТОКЕН_ЕСЛИ_ЗАПУСКАЕТЕ_ЛОКАЛЬНО")
# Секретная команда для получения прав админа (без слэша в начале)
ADMIN_SECRET_CMD = os.getenv("ADMIN_SECRET_CMD", "getadmin_7799")
DB_NAME = "giveaway.db"
MIN_VOTES_TO_PASS = 3
# ====================================================================

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)


class AdminStates(StatesGroup):
    waiting_for_channel = State()


# ================= РАБОТА С БАЗОЙ ДАННЫХ =================
async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS participants (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                votes INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS voters (
                voter_id INTEGER PRIMARY KEY,
                voted_for_id INTEGER
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS channels (
                channel_id TEXT PRIMARY KEY,
                title TEXT,
                invite_link TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY
            )
        """)
        await db.commit()


async def is_admin(user_id: int) -> bool:
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT 1 FROM admins WHERE user_id = ?", (user_id,)) as cursor:
            return await cursor.fetchone() is not None


# ================= ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ =================
async def check_subscriptions(user_id: int) -> list:
    not_subscribed = []
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT channel_id, title, invite_link FROM channels") as cursor:
            channels = await cursor.fetchall()

    for channel_id, title, invite_link in channels:
        try:
            member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
            if member.status in ["left", "kicked"]:
                not_subscribed.append((title, invite_link))
        except TelegramBadRequest:
            logging.warning(f"Не удалось проверить подписку на канал {channel_id}")
    return not_subscribed


def get_sub_keyboard(not_subscribed: list, target_participant_id: int = None) -> InlineKeyboardMarkup:
    buttons = []
    for title, link in not_subscribed:
        buttons.append([InlineKeyboardButton(text=f"📢 Подписаться: {title}", url=link)])

    cb_data = f"check_sub:{target_participant_id}" if target_participant_id else "check_sub:0"
    buttons.append([InlineKeyboardButton(text="✅ Я подписался", callback_data=cb_data)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def get_participants_keyboard(page: int = 0, per_page: int = 10) -> InlineKeyboardMarkup:
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT user_id, username, votes FROM participants ORDER BY votes DESC") as cursor:
            rows = await cursor.fetchall()

    buttons = []
    start = page * per_page
    end = start + per_page
    current_rows = rows[start:end]

    for user_id, username, votes in current_rows:
        buttons.append([
            InlineKeyboardButton(
                text=f"@{username} — {votes} гол.",
                callback_data=f"vote:{user_id}"
            )
        ])

    nav_buttons = []
    if page > 0:
        nav_buttons.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"page:{page - 1}"))
    if end < len(rows):
        nav_buttons.append(InlineKeyboardButton(text="Вперед ➡️", callback_data=f"page:{page + 1}"))
    if nav_buttons:
        buttons.append(nav_buttons)

    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def generate_stats_text() -> str:
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT username, votes FROM participants ORDER BY votes DESC") as cursor:
            rows = await cursor.fetchall()

    if not rows:
        return "Участников пока нет."

    lines = ["📊 <b>Список участников и голосов:</b>\n"]
    for idx, (username, votes) in enumerate(rows, 1):
        status = "✅" if votes >= MIN_VOTES_TO_PASS else "⏳"
        lines.append(f"{idx}. @{username} — <b>{votes}</b> гол. {status}")
    return "\n".join(lines)


async def generate_groups_text() -> str:
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute(
            "SELECT username, votes FROM participants WHERE votes >= ?",
            (MIN_VOTES_TO_PASS,)
        ) as cursor:
            passed = await cursor.fetchall()

    if not passed:
        return f"❌ Нет ни одного участника, набравшего минимум {MIN_VOTES_TO_PASS} голоса!"

    passed_list = list(passed)
    random.shuffle(passed_list)

    groups_text = [f"🏆 <b>Сформированные группы (прошли отбор ≥{MIN_VOTES_TO_PASS} голосов):</b>\n"]
    group_num = 1

    for i in range(0, len(passed_list), 2):
        pair = passed_list[i:i + 2]
        if len(pair) == 2:
            u1, v1 = pair[0]
            u2, v2 = pair[1]
            groups_text.append(f"<b>Группа №{group_num}:</b> @{u1} ({v1} гол.) + @{u2} ({v2} гол.)")
        else:
            u1, v1 = pair[0]
            groups_text.append(f"<b>Группа №{group_num} (без пары):</b> @{u1} ({v1} гол.)")
        group_num += 1

    return "\n".join(groups_text)


# ================= ПОЛЬЗОВАТЕЛЬСКИЕ КОМАНДЫ (/start, /help) =================
@router.message(Command("help"))
async def cmd_help(message: Message):
    bot_info = await bot.get_me()
    text = (
        "ℹ️ <b>Справка по работе бота:</b>\n\n"
        "🗳 <b>Как проголосовать:</b>\n"
        "Перейдите по ссылке для голосования, выберите участника из списка и подпишитесь на каналы спонсоров (если бот попросит). Один человек может отдать только 1 голос.\n"
        f"Ссылка: https://t.me/{bot_info.username}?start=vote\n\n"
        "🙋‍♂️ <b>Как стать участником:</b>\n"
        "Убедитесь, что у вас в настройках Telegram установлен <b>@username</b>, и перейдите по ссылке регистрации. Чтобы пройти в следующий этап (распределение по парам), нужно набрать минимум <b>3 голоса</b>.\n"
        f"Ссылка: https://t.me/{bot_info.username}?start=join"
    )

    if await is_admin(message.from_user.id):
        text += (
            "\n\n👑 <b>Команды администратора:</b>\n"
            "/admin — открыть панель управления\n"
            "/stats — таблица участников и голосов\n"
            "/groups — сформировать пары по 2 чел. (≥3 голосов)\n"
            "/reset — очистить участников и голоса (новый розыгрыш)"
        )

    await message.answer(text, parse_mode="HTML", disable_web_page_preview=True)


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject):
    args = command.args
    user = message.from_user

    # СЦЕНАРИЙ 2: Регистрация участника (?start=join)
    if args == "join":
        if not user.username:
            await message.answer(
                "❌ <b>Для участия в розыгрыше у вас должен быть установлен @username в настройках Telegram!</b>\n\n"
                "Установите его и перейдите по ссылке заново.",
                parse_mode="HTML"
            )
            return

        async with aiosqlite.connect(DB_NAME) as db:
            async with db.execute("SELECT user_id, votes FROM participants WHERE user_id = ?", (user.id,)) as cursor:
                existing = await cursor.fetchone()

            if existing:
                await message.answer(
                    f"Вы уже участвуете в розыгрыше под юзом <b>@{user.username}</b>!\n"
                    f"Ваши текущие голоса: <b>{existing[1]}</b> (минимум для прохода: {MIN_VOTES_TO_PASS}).",
                    parse_mode="HTML"
                )
            else:
                await db.execute(
                    "INSERT INTO participants (user_id, username, votes) VALUES (?, ?, 0)",
                    (user.id, user.username)
                )
                await db.commit()
                bot_info = await bot.get_me()
                vote_link = f"https://t.me/{bot_info.username}?start=vote"
                await message.answer(
                    f"🎉 <b>Вы успешно зарегистрированы как участник!</b>\n\n"
                    f"Ваш юз <b>@{user.username}</b> теперь отображается в общем списке.\n"
                    f"Чтобы пройти дальше, вам нужно набрать минимум <b>{MIN_VOTES_TO_PASS} голоса</b>.\n\n"
                    f"Отправляйте друзьям ссылку для голосования:\n{vote_link}",
                    parse_mode="HTML"
                )
        return

    # СЦЕНАРИЙ 1: Голосование (?start=vote или обычный /start)
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT COUNT(*) FROM participants") as cursor:
            count = (await cursor.fetchone())[0]

    if count == 0:
        await message.answer("Пока нет ни одного участника для голосования. Нажмите /help для информации.")
        return

    kb = await get_participants_keyboard(page=0)
    await message.answer(
        "🗳 <b>Голосование за участников!</b>\n\n"
        "Выберите участника из списка ниже, чтобы отдать за него свой голос:",
        reply_markup=kb,
        parse_mode="HTML"
    )


# ================= ГОЛОСОВАНИЕ И ПРОВЕРКА ПОДПИСКИ =================
@router.callback_query(F.data.startswith("page:"))
async def cb_page(callback: CallbackQuery):
    page = int(callback.data.split(":")[1])
    kb = await get_participants_keyboard(page=page)
    await callback.message.edit_reply_markup(reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("vote:"))
async def cb_vote(callback: CallbackQuery):
    target_id = int(callback.data.split(":")[1])
    await process_vote(callback, callback.from_user.id, target_id)


@router.callback_query(F.data.startswith("check_sub:"))
async def cb_check_sub(callback: CallbackQuery):
    target_id = int(callback.data.split(":")[1])
    voter_id = callback.from_user.id

    if target_id == 0:
        not_sub = await check_subscriptions(voter_id)
        if not not_sub:
            kb = await get_participants_keyboard(page=0)
            await callback.message.edit_text("Спасибо за подписку! Выберите участника:", reply_markup=kb)
        else:
            await callback.answer("❌ Вы подписались не на все каналы!", show_alert=True)
        return

    await process_vote(callback, voter_id, target_id)


async def process_vote(callback: CallbackQuery, voter_id: int, target_id: int):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT voted_for_id FROM voters WHERE voter_id = ?", (voter_id,)) as cursor:
            already_voted = await cursor.fetchone()

    if already_voted:
        await callback.answer("⚠️ Вы уже отдали свой голос в этом розыгрыше!", show_alert=True)
        return

    not_subscribed = await check_subscriptions(voter_id)
    if not_subscribed:
        kb = get_sub_keyboard(not_subscribed, target_participant_id=target_id)
        await callback.message.answer(
            "❗️ <b>Чтобы ваш голос был засчитан, подпишитесь на каналы спонсоров:</b>",
            reply_markup=kb,
            parse_mode="HTML"
        )
        await callback.answer()
        return

    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT username FROM participants WHERE user_id = ?", (target_id,)) as cursor:
            participant = await cursor.fetchone()

        if not participant:
            await callback.answer("Участник не найден.", show_alert=True)
            return

        await db.execute("INSERT INTO voters (voter_id, voted_for_id) VALUES (?, ?)", (voter_id, target_id))
        await db.execute("UPDATE participants SET votes = votes + 1 WHERE user_id = ?", (target_id,))
        await db.commit()

    await callback.answer(f"✅ Ваш голос за @{participant[0]} успешно принят!", show_alert=True)
    kb = await get_participants_keyboard(page=0)
    try:
        await callback.message.edit_text(
            "🗳 <b>Голосование за участников!</b>\n\n"
            f"Вы проголосовали за <b>@{participant[0]}</b>.",
            reply_markup=kb,
            parse_mode="HTML"
        )
    except TelegramBadRequest:
        pass


# ================= АДМИН-КОМАНДЫ И ПАНЕЛЬ =================
@router.message(Command(ADMIN_SECRET_CMD))
async def cmd_become_admin(message: Message):
    """Секретная команда для получения прав администратора."""
    user_id = message.from_user.id
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("INSERT OR IGNORE INTO admins (user_id) VALUES (?)", (user_id,))
        await db.commit()
    await message.answer(
        "👑 <b>Вы успешно авторизованы как администратор!</b>\n"
        "Используйте /admin для открытия панели управления или /help для списка команд.",
        parse_mode="HTML"
    )


def get_admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔗 Получить ссылки (Участие / Голосование)", callback_data="admin:links")],
        [InlineKeyboardButton(text="➕ Добавить канал для подписки", callback_data="admin:add_channel")],
        [InlineKeyboardButton(text="🗑 Удалить все каналы", callback_data="admin:clear_channels")],
        [InlineKeyboardButton(text="📊 Статистика участников", callback_data="admin:stats")],
        [InlineKeyboardButton(text="👥 Сформировать группы по 2 чел. (≥3 гол.)", callback_data="admin:make_groups")],
    ])


@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if not await is_admin(message.from_user.id):
        return
    await message.answer("⚙️ <b>Панель администратора</b>", reply_markup=get_admin_keyboard(), parse_mode="HTML")


@router.message(Command("stats"))
async def cmd_stats(message: Message):
    if not await is_admin(message.from_user.id):
        return
    text = await generate_stats_text()
    await message.answer(text, parse_mode="HTML")


@router.message(Command("groups"))
async def cmd_groups(message: Message):
    if not await is_admin(message.from_user.id):
        return
    text = await generate_groups_text()
    await message.answer(text, parse_mode="HTML")


@router.message(Command("reset"))
async def cmd_reset(message: Message):
    if not await is_admin(message.from_user.id):
        return
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM participants")
        await db.execute("DELETE FROM voters")
        await db.commit()
    await message.answer("🔄 <b>База участников и голосов полностью очищена!</b>\nОбязательные каналы и права админов сохранены.", parse_mode="HTML")


@router.callback_query(F.data == "admin:links")
async def admin_links(callback: CallbackQuery):
    if not await is_admin(callback.from_user.id):
        return
    bot_info = await bot.get_me()
    text = (
        "🔗 <b>Ссылки для запуска сценариев:</b>\n\n"
        f"1️⃣ <b>Для голосования (Сценарий 1):</b>\n<code>https://t.me/{bot_info.username}?start=vote</code>\n\n"
        f"2️⃣ <b>Для регистрации участников (Сценарий 2):</b>\n<code>https://t.me/{bot_info.username}?start=join</code>"
    )
    await callback.message.answer(text, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "admin:add_channel")
async def admin_add_channel(callback: CallbackQuery, state: FSMContext):
    if not await is_admin(callback.from_user.id):
        return
    await state.set_state(AdminStates.waiting_for_channel)
    await callback.message.answer(
        "Отправьте данные канала в формате:\n"
        "<code>@username_канала | Название кнопки | https://t.me/ссылка</code>\n\n"
        "<i>Важно: бот должен быть добавлен в этот канал как администратор!</i>\n"
        "Для отмены напишите /cancel",
        parse_mode="HTML"
    )
    await callback.answer()


@router.message(AdminStates.waiting_for_channel)
async def process_add_channel(message: Message, state: FSMContext):
    if message.text == "/cancel":
        await state.clear()
        await message.answer("Отменено.")
        return

    parts = [p.strip() for p in message.text.split("|")]
    if len(parts) != 3:
        await message.answer(
            "❌ Неверный формат. Используйте разделитель <code>|</code>:\n"
            "Открытый: <code>@channel | Мой канал | https://t.me/channel</code>\n"
            "Закрытый: <code>-1001234567890 | Мой закрытый канал | https://t.me/+AbCdEfGh</code>",
            parse_mode="HTML"
        )
        return

    channel_id, title, link = parts
    if channel_id.lstrip("-").isdigit():
        lookup_id = int(channel_id)
    else:
        lookup_id = channel_id

    try:
        chat = await bot.get_chat(lookup_id)
        real_id = str(chat.id)
    except Exception as e:
        await message.answer(
            f"❌ Не удалось найти канал или бот не является в нем админом.\n"
            f"Для закрытого канала укажите числовой ID вида <code>-100...</code> (можно переслать пост из канала в @JsonDumpBot или @userinfobot).\n"
            f"Ошибка: {e}",
            parse_mode="HTML"
        )
        return

    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "INSERT OR REPLACE INTO channels (channel_id, title, invite_link) VALUES (?, ?, ?)",
            (real_id, title, link)
        )
        await db.commit()

    await state.clear()
    await message.answer(f"✅ Канал <b>{title}</b> успешно добавлен в обязательные подписки!", parse_mode="HTML")


@router.callback_query(F.data == "admin:clear_channels")
async def admin_clear_channels(callback: CallbackQuery):
    if not await is_admin(callback.from_user.id):
        return
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM channels")
        await db.commit()
    await callback.answer("🗑 Список обязательных каналов очищен!", show_alert=True)


@router.callback_query(F.data == "admin:stats")
async def admin_stats(callback: CallbackQuery):
    if not await is_admin(callback.from_user.id):
        return
    text = await generate_stats_text()
    await callback.message.answer(text, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "admin:make_groups")
async def admin_make_groups(callback: CallbackQuery):
    if not await is_admin(callback.from_user.id):
        return
    text = await generate_groups_text()
    await callback.message.answer(text, parse_mode="HTML")
    await callback.answer()


# ================= ВЕБ-СЕРВЕР ДЛЯ RENDER И ЗАПУСК =================
async def health_check(request):
    return web.Response(text="Bot is running!")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def keep_alive():
    url = os.getenv("RENDER_EXTERNAL_URL")
    if not url:
        return
    await asyncio.sleep(30)
    async with aiohttp.ClientSession() as session:
        while True:
            try:
                async with session.get(url, timeout=15) as resp:
                    logging.info(f"Keep-alive ping to {url}: {resp.status}")
            except Exception as e:
                logging.warning(f"Keep-alive ping failed: {e}")
            await asyncio.sleep(600)


async def main():
    await init_db()
    await start_web_server()
    asyncio.create_task(keep_alive())
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
