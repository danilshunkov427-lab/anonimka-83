import asyncio
import os
import sqlite3
import time
from html import escape

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton
)
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
ADMIN_IDS = {
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}
DB_PATH = os.getenv("DB_PATH", "bot.sqlite3")
COOLDOWN_SECONDS = 60

if not BOT_TOKEN:
    raise RuntimeError("Укажи BOT_TOKEN в файле .env")
if not CHANNEL_ID:
    raise RuntimeError("Укажи CHANNEL_ID в файле .env")
if not ADMIN_IDS:
    raise RuntimeError("Укажи хотя бы один ADMIN_ID в файле .env")

bot = Bot(BOT_TOKEN)
dp = Dispatcher()
waiting_users = set()
db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row

db.executescript("""
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at INTEGER NOT NULL,
    channel_message_id INTEGER
);
CREATE TABLE IF NOT EXISTS blocked_users (
    user_id INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id INTEGER NOT NULL,
    reporter_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    UNIQUE(submission_id, reporter_id)
);
""")
db.commit()

main_keyboard = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="✉️ Отправить анонимно")],
              [KeyboardButton(text="📋 Правила"), KeyboardButton(text="❌ Отмена")]],
    resize_keyboard=True
)

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS

def is_blocked(user_id: int) -> bool:
    return db.execute(
        "SELECT 1 FROM blocked_users WHERE user_id = ?", (user_id,)
    ).fetchone() is not None

def moderation_keyboard(submission_id: int, user_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Опубликовать", callback_data=f"approve:{submission_id}")],
        [InlineKeyboardButton(text="🗑 Отклонить", callback_data=f"reject:{submission_id}")],
        [InlineKeyboardButton(text="🚫 Отклонить и заблокировать", callback_data=f"block:{submission_id}")]
    ])

@dp.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "Привет! Это анонимный бот лицея. Нажми «Отправить анонимно», "
        "затем напиши сообщение.\n\n"
        "Важно: сообщение сначала проверяет модератор. Не отправляй угрозы, "
        "травлю, оскорбления, интимные материалы или чужие личные данные. "
        "Не указывай телефоны, адреса и другие сведения, по которым можно "
        "опознать человека.\n\n"
        "Для работы бота технически сохраняется Telegram ID отправителя, "
        "чтобы модерировать спам и жалобы. Он не публикуется в канале.",
        reply_markup=main_keyboard
    )

@dp.message(Command("rules"))
@dp.message(F.text == "📋 Правила")
async def rules(message: Message):
    await message.answer(
        "Правила:\n"
        "• уважай учеников и сотрудников;\n"
        "• не публикуй личные данные;\n"
        "• никаких угроз, травли и унижений;\n"
        "• не отправляй интимные материалы;\n"
        "• публикации проходят проверку.\n\n"
        "Модераторы могут отклонять сообщения и блокировать отправителей.",
        reply_markup=main_keyboard
    )

@dp.message(Command("cancel"))
@dp.message(F.text == "❌ Отмена")
async def cancel(message: Message):
    waiting_users.discard(message.from_user.id)
    await message.answer("Отправка отменена.", reply_markup=main_keyboard)

@dp.message(F.text == "✉️ Отправить анонимно")
async def begin_send(message: Message):
    if is_blocked(message.from_user.id):
        await message.answer("Отправка сообщений для этого аккаунта недоступна.")
        return
    waiting_users.add(message.from_user.id)
    await message.answer(
        "Напиши одно текстовое сообщение. Оно попадёт модераторам, "
        "а в канал — только после одобрения. Для отмены нажми «Отмена»."
    )

@dp.message(F.text)
async def receive_text(message: Message):
    user_id = message.from_user.id
    if user_id not in waiting_users:
        await message.answer("Чтобы отправить сообщение, нажми «✉️ Отправить анонимно».",
                             reply_markup=main_keyboard)
        return

    waiting_users.discard(user_id)
    if is_blocked(user_id):
        await message.answer("Отправка сообщений для этого аккаунта недоступна.")
        return

    body = (message.text or "").strip()
    if not body or body.startswith("/"):
        await message.answer("Отправь обычный текст или нажми «Отмена».")
        return
    if len(body) > 1500:
        await message.answer("Сообщение слишком длинное. Максимум — 1500 символов.")
        return

    now = int(time.time())
    last = db.execute(
        "SELECT created_at FROM submissions WHERE user_id = ? ORDER BY id DESC LIMIT 1",
        (user_id,)
    ).fetchone()
    if last and now - last["created_at"] < COOLDOWN_SECONDS:
        await message.answer("Подожди немного перед следующей отправкой.")
        return

    cur = db.execute(
        "INSERT INTO submissions(user_id, text, created_at) VALUES (?, ?, ?)",
        (user_id, body, now)
    )
    submission_id = cur.lastrowid
    db.commit()

    admin_text = (
        f"<b>Новое сообщение на проверку №{submission_id}</b>\n\n"
        f"{escape(body)}\n\n"
        f"<i>Отправитель скрыт от канала. ID доступен только для модерации.</i>"
    )
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id, admin_text, parse_mode="HTML",
                reply_markup=moderation_keyboard(submission_id, user_id)
            )
        except Exception:
            pass

    await message.answer("Готово! Сообщение отправлено на проверку.", reply_markup=main_keyboard)

async def get_submission(submission_id: int):
    return db.execute(
        "SELECT * FROM submissions WHERE id = ?", (submission_id,)
    ).fetchone()

@dp.callback_query(F.data.startswith(("approve:", "reject:", "block:")))
async def moderate(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Нет доступа.", show_alert=True)
        return

    action, raw_id = callback.data.split(":", 1)
    if not raw_id.isdigit():
        await callback.answer("Некорректный запрос.")
        return
    submission_id = int(raw_id)
    row = await get_submission(submission_id)
    if not row or row["status"] != "pending":
        await callback.answer("Сообщение уже обработано или не найдено.", show_alert=True)
        return

    if action == "approve":
        try:
            sent = await bot.send_message(
                CHANNEL_ID,
                f"💬 <b>Анонимно:</b>\n\n{escape(row['text'])}",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(
                        text="⚑ Пожаловаться",
                        callback_data=f"report:{submission_id}"
                    )
                ]])
            )
        except Exception:
            await callback.answer(
                "Не удалось опубликовать. Проверь, что бот — администратор канала.",
                show_alert=True
            )
            return
        db.execute(
            "UPDATE submissions SET status = 'published', channel_message_id = ? WHERE id = ?",
            (sent.message_id, submission_id)
        )
        db.commit()
        result = "Опубликовано."
    elif action == "reject":
        db.execute("UPDATE submissions SET status = 'rejected' WHERE id = ?", (submission_id,))
        db.commit()
        result = "Отклонено."
    else:
        db.execute("UPDATE submissions SET status = 'rejected' WHERE id = ?", (submission_id,))
        db.execute("INSERT OR IGNORE INTO blocked_users(user_id) VALUES (?)", (row["user_id"],))
        db.commit()
        result = "Отклонено, отправитель заблокирован."

    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(f"Сообщение №{submission_id}: {result}")
    await callback.answer(result)

@dp.callback_query(F.data.startswith("report:"))
async def report_post(callback: CallbackQuery):
    raw_id = callback.data.split(":", 1)[1]
    if not raw_id.isdigit():
        await callback.answer("Некорректная жалоба.")
        return
    submission_id = int(raw_id)
    row = await get_submission(submission_id)
    if not row or row["status"] != "published":
        await callback.answer("Публикация не найдена.")
        return

    try:
        db.execute(
            "INSERT INTO reports(submission_id, reporter_id, created_at) VALUES (?, ?, ?)",
            (submission_id, callback.from_user.id, int(time.time()))
        )
        db.commit()
    except sqlite3.IntegrityError:
        await callback.answer("Ты уже отправлял жалобу на эту публикацию.", show_alert=True)
        return

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                f"⚑ Жалоба на публикацию №{submission_id}.\n"
                "Проверьте её в канале и при необходимости удалите вручную."
            )
        except Exception:
            pass
    await callback.answer("Жалоба отправлена модераторам. Спасибо.", show_alert=True)

@dp.message()
async def unsupported(message: Message):
    await message.answer("Пока принимаются только текстовые сообщения.",
                         reply_markup=main_keyboard)

async def main():
    print("Бот запущен.")
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        db.close()
