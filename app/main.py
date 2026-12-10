"""Telegram bot: event selection, admin commands and durable upload worker."""
import asyncio
import logging
import mimetypes
import os
import re
import tempfile
from datetime import date
from pathlib import Path
from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, Update
from telegram.ext import (
    Application, ApplicationBuilder, CallbackQueryHandler, CommandHandler,
    ContextTypes, MessageHandler, filters,
)
from app.db import Store
from app import drive

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger(__name__)
load_dotenv()
SETTINGS = dict(os.environ)
DATA_DIR = Path(SETTINGS.get("DATA_DIR", "./data"))
STORE = Store(str(DATA_DIR))
ADMIN_IDS = {int(x) for x in SETTINGS.get("ADMIN_TELEGRAM_IDS", "").split(",") if x.strip().isdigit()}


def admin(update: Update):
    return bool(update.effective_user and update.effective_user.id in ADMIN_IDS)


CHANGE_EVENT = "Змінити подію"
ADD_EVENT = "Додати подію"
CLOSE_EVENT = "Закрити подію"
WAITING_FOR_EVENT = "waiting_for_event_details"
PAGE_SIZE = 12


def private(update):
    return update.effective_chat is not None and update.effective_chat.type == "private"


def keyboard(update):
    rows = [[CHANGE_EVENT]]
    if admin(update):
        rows.append([ADD_EVENT, CLOSE_EVENT])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True)


def menu(action="event", page=0):
    items = STORE.active_events()
    if not items:
        return None
    page = min(page, (len(items) - 1) // PAGE_SIZE)
    offset = page * PAGE_SIZE
    rows = [
        [InlineKeyboardButton(f'{e["event_date"]} · {e["name"]}', callback_data=f'{action}:{e["id"]}')]
        for e in items[offset:offset + PAGE_SIZE]
    ]
    nav = []
    if page:
        nav.append(InlineKeyboardButton("‹ Назад", callback_data=f"page:{action}:{page - 1}"))
    if offset + PAGE_SIZE < len(items):
        nav.append(InlineKeyboardButton("Далі ›", callback_data=f"page:{action}:{page + 1}"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(rows)


def event_label(event):
    return f'{event["name"]} ({event["event_date"]})'


async def show_events(message, action="event"):
    choices = menu(action)
    text = ("Яку подію закрити?" if action == "closepick" else "Оберіть подію:") if choices else "Наразі відкритих подій немає."
    await message.reply_text(text, reply_markup=choices)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not private(update):
        return
    context.user_data.pop(WAITING_FOR_EVENT, None)
    selected = STORE.selected_event(update.effective_user.id)
    status = f"Зараз обрано: {event_label(selected)}." if selected else "Спочатку оберіть подію."
    await update.message.reply_text(
        f"Вітаємо! {status}\nДля оригінальної якості фото надсилайте як файл.",
        reply_markup=keyboard(update),
    )
    await show_events(update.message)


async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Ваш Telegram ID: {update.effective_user.id}")


async def events(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not private(update):
        return
    context.user_data.pop(WAITING_FOR_EVENT, None)
    selected = STORE.selected_event(update.effective_user.id)
    status = f"Зараз обрано: {event_label(selected)}." if selected else "Активну подію ще не обрано."
    await update.message.reply_text(status, reply_markup=keyboard(update))
    await show_events(update.message)


async def turn_page(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    _, action, page = query.data.split(":")
    if not private(update) or (action == "closepick" and not admin(update)):
        await query.answer("Дія недоступна.", show_alert=True)
        return
    choices = menu(action, int(page))
    if not choices:
        await query.answer("Відкритих подій немає.", show_alert=True)
        return
    await query.answer()
    if choices != query.message.reply_markup:
        await query.edit_message_reply_markup(reply_markup=choices)


async def choose(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not private(update):
        await query.answer("Вибір подій доступний у приватному чаті.", show_alert=True)
        return
    context.user_data.pop(WAITING_FOR_EVENT, None)
    try:
        event_id = int(query.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await query.answer("Помилкова подія", show_alert=True)
        return
    if STORE.select(query.from_user.id, event_id):
        selected = STORE.get_event(event_id)
        await query.answer()
        await query.edit_message_text(
            f'Обрано: {selected["name"]} ({selected["event_date"]}).\n'
            "Наступні фото, відео й файли підуть у цю подію."
        )
    else:
        await query.answer("Подія недоступна. Натисніть /events", show_alert=True)


async def add_event(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not private(update) or not admin(update):
        await update.message.reply_text("Доступ лише адміністратору в приватному чаті.")
        return
    context.user_data.pop(WAITING_FOR_EVENT, None)
    await create_event_from_text(update.message, " ".join(context.args or []))


async def create_event_from_text(message, text):
    parts = text.split(maxsplit=1)
    if len(parts) != 2:
        await message.reply_text("Введіть дату й назву, наприклад: 2026-12-20 Ранковий урок")
        return False
    day, name = parts[0], parts[1].strip()
    try:
        event_day = date.fromisoformat(day)
        if event_day.isoformat() != day:
            raise ValueError()
    except ValueError:
        await message.reply_text("Дата має бути у форматі YYYY-MM-DD.")
        return False
    if not name or len(name) > 100:
        await message.reply_text("Назва повинна мати від 1 до 100 символів.")
        return False
    try:
        folder = await asyncio.to_thread(drive.create_event_folder, SETTINGS, day, name)
        event_id = STORE.add_event(name, day, folder)
    except Exception:
        log.exception("Failed to create event")
        await message.reply_text("Не вдалося створити подію в Google Drive.")
        return False
    await message.reply_text(f"✅ Створено подію #{event_id}: {name} ({day})")
    return True


async def close_event(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not private(update) or not admin(update):
        await update.message.reply_text("Доступ лише адміністратору в приватному чаті.")
        return
    context.user_data.pop(WAITING_FOR_EVENT, None)
    args = context.args or []
    if len(args) != 1 or not args[0].isdigit():
        await update.message.reply_text("Формат: /close_event ID")
        return
    closed = STORE.close_event(int(args[0]))
    await update.message.reply_text("✅ Подію закрито. Папка та файли залишилися на Диску." if closed else "Активної події з таким ID немає.")


async def menu_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    label = message.text.strip()
    if label == CHANGE_EVENT:
        await events(update, context)
    elif label in (ADD_EVENT, CLOSE_EVENT):
        context.user_data.pop(WAITING_FOR_EVENT, None)
        if not admin(update):
            await message.reply_text("Доступ лише адміністратору.", reply_markup=keyboard(update))
        elif label == ADD_EVENT:
            context.user_data[WAITING_FOR_EVENT] = True
            await message.reply_text("Введіть дату й назву, наприклад: 2026-12-20 Ранковий урок. Скасувати: /cancel")
        else:
            await show_events(message, "closepick")
    elif context.user_data.get(WAITING_FOR_EVENT) and admin(update):
        if await create_event_from_text(message, label):
            context.user_data.pop(WAITING_FOR_EVENT, None)


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if private(update):
        context.user_data.pop(WAITING_FOR_EVENT, None)
        await update.message.reply_text("Дію скасовано. Обрану подію не змінено.", reply_markup=keyboard(update))


async def close_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not private(update) or not admin(update):
        await query.answer("Доступ лише адміністратору.", show_alert=True)
        return
    action, value = query.data.split(":", 1)
    if action == "closecancel":
        await query.answer()
        await query.edit_message_text("Закриття скасовано.")
        return
    event_id = int(value)
    event = STORE.get_event(event_id)
    if not event or not event["active"]:
        await query.answer("Ця подія вже не активна.", show_alert=True)
        return
    await query.answer()
    if action == "closepick":
        await query.edit_message_text(
            f"Закрити «{event_label(event)}» для нових завантажень? Папка та файли залишаться на Диску.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("Підтвердити закриття", callback_data=f"closeyes:{event_id}"),
                InlineKeyboardButton("Скасувати", callback_data="closecancel:0"),
            ]]),
        )
    elif action == "closeyes":
        closed = STORE.close_event(event_id)
        await query.edit_message_text(
            f"✅ Подію «{event_label(event)}» закрито. Папка та файли залишилися на Диску."
            if closed else "Ця подія вже не активна."
        )


def media_info(message):
    if message.photo:
        photo = message.photo[-1]
        return photo.file_id, f"photo_{message.message_id}.jpg", "image/jpeg"
    media = message.video or message.document
    if not media:
        return None
    filename = getattr(media, "file_name", None) or f"media_{message.message_id}"
    filename = re.sub(r'[/\\\x00-\x1f]+', "_", filename)[:180]
    kind = getattr(media, "mime_type", None) or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return media.file_id, filename, kind


async def receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or message.chat.type != "private":
        return
    event = STORE.selected_event(message.from_user.id)
    if event is None:
        await message.reply_text("Спочатку оберіть подію.", reply_markup=keyboard(update))
        await show_events(message)
        return
    payload = media_info(message)
    if payload is None:
        return
    added = STORE.enqueue(message.chat.id, message.message_id, message.from_user.id,
                          event["id"], *payload)
    await message.reply_text(f"📥 Файл прийнято в чергу: {event_label(event)}." if added else "Цей файл уже прийнято.")


async def worker(application: Application):
    while True:
        job = STORE.next_job()
        if job is None:
            await asyncio.sleep(2)
            continue
        path = None
        try:
            file = await application.bot.get_file(job["telegram_file_id"])
            fd, path = tempfile.mkstemp(prefix="upload_", dir=str(DATA_DIR))
            os.close(fd)
            await file.download_to_drive(custom_path=path)
            drive_id = await asyncio.to_thread(
                drive.upload, SETTINGS, path, job["folder_id"], job["filename"], job["mime_type"]
            )
            STORE.completed(job["id"], drive_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("Upload job %s failed", job["id"])
            retry = job["attempts"] < 3
            STORE.failed(job["id"], type(exc).__name__ + ": " + str(exc), retry)
            if not retry:
                try:
                    await application.bot.send_message(
                        job["chat_id"], "❌ Завантажити файл не вдалося. Зверніться до адміністратора."
                    )
                except Exception:
                    log.exception("Cannot send failure notice")
            else:
                await asyncio.sleep(min(30, 2 ** job["attempts"]))
        else:
            try:
                await application.bot.send_message(
                    job["chat_id"],
                    f'✅ Збережено: {job["filename"]}\nПодія: {job["event_name"]} ({job["event_date"]})',
                )
            except Exception:
                log.exception("Cannot send success notice for job %s", job["id"])
        finally:
            if path:
                Path(path).unlink(missing_ok=True)


async def post_init(application: Application):
    application.bot_data["worker_task"] = asyncio.create_task(worker(application))


async def post_shutdown(application: Application):
    task = application.bot_data.get("worker_task")
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def main():
    token = SETTINGS.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is missing")
    builder = ApplicationBuilder().token(token).post_init(post_init).post_shutdown(post_shutdown)
    if SETTINGS.get("TELEGRAM_LOCAL_API_URL"):
        builder = builder.base_url(SETTINGS["TELEGRAM_LOCAL_API_URL"])
        builder = builder.base_file_url(SETTINGS["TELEGRAM_LOCAL_FILE_URL"]).local_mode(True)
    application = builder.build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("events", events))
    application.add_handler(CommandHandler("myid", myid))
    application.add_handler(CommandHandler("add_event", add_event))
    application.add_handler(CommandHandler("close_event", close_event))
    application.add_handler(CallbackQueryHandler(choose, pattern=r"^event:\d+$"))
    application.add_handler(CommandHandler("cancel", cancel))
    application.add_handler(CallbackQueryHandler(turn_page, pattern=r"^page:(event|closepick):[0-9]+$"))
    application.add_handler(CallbackQueryHandler(close_choice, pattern=r"^(closepick|closeyes|closecancel):[0-9]+$"))
    application.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, menu_text))
    application.add_handler(MessageHandler(filters.ChatType.PRIVATE & (
        filters.PHOTO | filters.VIDEO | filters.Document.ALL), receive))
    application.run_polling()


if __name__ == "__main__":
    main()
