"""
Support bot — принимает обращения пользователей, пересылает менеджеру,
позволяет менеджеру выбрать пользователя и отправить ответ.

Поддерживает: текст и фото (в обе стороны).
Лимит: 3 сообщения за 1 час с одного аккаунта.
"""

from __future__ import annotations

import logging
import os
import time
from collections import defaultdict

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s",
)
log = logging.getLogger(__name__)

BOT_TOKEN       = os.environ["SUPPORT_BOT_TOKEN"]
MANAGER_CHAT_ID = int(os.environ.get("SUPPORT_MANAGER_CHAT_ID", "3804075072"))

RATE_LIMIT_COUNT  = 5
RATE_LIMIT_WINDOW = 3600  # 1 час

# user_id -> [unix timestamps] отправленных сообщений
_rate: dict[int, list[float]] = defaultdict(list)

# user_id -> {id, username, first_name}  — ожидают ответа
_pending: dict[int, dict] = {}

# chat_id -> user_id  — менеджер выбрал пользователя, ждём ответ
_replying: dict[int, int] = {}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _check_rate(user_id: int) -> tuple[bool, int]:
    """(allowed, seconds_to_wait)"""
    now   = time.time()
    times = [t for t in _rate[user_id] if now - t < RATE_LIMIT_WINDOW]
    _rate[user_id] = times
    if len(times) >= RATE_LIMIT_COUNT:
        return False, int(RATE_LIMIT_WINDOW - (now - times[0]))
    return True, 0


def _keyboard() -> InlineKeyboardMarkup | None:
    if not _pending:
        return None
    buttons = []
    for uid, info in _pending.items():
        name     = info.get("first_name") or ""
        username = f" (@{info['username']})" if info.get("username") else ""
        buttons.append([InlineKeyboardButton(
            f"👤 {name}{username}  |  ID: {uid}",
            callback_data=f"reply:{uid}",
        )])
    return InlineKeyboardMarkup(buttons)


def _user_label(uid: int) -> str:
    info = _pending.get(uid, {})
    name = info.get("first_name") or str(uid)
    un   = f" (@{info['username']})" if info.get("username") else ""
    return f"{name}{un} (ID: {uid})"


def _get_photo_file_id(message) -> str | None:
    """Возвращает file_id наибольшего размера фото или None."""
    if message.photo:
        return message.photo[-1].file_id
    return None


# ---------------------------------------------------------------------------
# /start
# ---------------------------------------------------------------------------

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    if chat_id == MANAGER_CHAT_ID:
        kb   = _keyboard()
        text = "📋 Панель поддержки. Выберите пользователя для ответа:" if kb else "✅ Активных обращений нет."
        await update.message.reply_text(text, reply_markup=kb)
    else:
        await update.message.reply_text(
            "👋 Привет! Напишите ваше обращение или отправьте фото, и менеджер ответит вам в ближайшее время.\n\n"
            "⚠️ Максимум 3 сообщения в час."
        )


# ---------------------------------------------------------------------------
# Пользователь пишет боту
# ---------------------------------------------------------------------------

async def on_user_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id

    if chat_id == MANAGER_CHAT_ID:
        await _on_manager_reply(update, ctx)
        return

    user = update.effective_user
    uid  = user.id

    allowed, wait = _check_rate(uid)
    if not allowed:
        hrs  = wait // 3600
        mins = (wait % 3600) // 60
        secs = wait % 60
        if hrs:
            time_str = f"{hrs} ч {mins} мин"
        elif mins:
            time_str = f"{mins} мин {secs} сек"
        else:
            time_str = f"{secs} сек"
        await update.message.reply_text(
            f"⛔ У вас нет доступных сообщений.\n"
            f"Лимит: {RATE_LIMIT_COUNT} сообщений в час.\n"
            f"До снятия ограничения: {time_str}."
        )
        return

    _rate[uid].append(time.time())

    _pending[uid] = {
        "id":         uid,
        "username":   user.username,
        "first_name": user.first_name or "",
    }

    name     = user.first_name or ""
    username = f" (@{user.username})" if user.username else ""
    kb       = _keyboard()

    header = (
        f"📩 *Новое обращение*\n"
        f"👤 {name}{username}\n"
        f"🆔 TG ID: `{uid}`"
    )

    photo_id = _get_photo_file_id(update.message)

    if photo_id:
        user_caption = update.message.caption or ""
        caption = f"{header}\n\n💬 {user_caption}" if user_caption else header
        await ctx.bot.send_photo(
            chat_id=MANAGER_CHAT_ID,
            photo=photo_id,
            caption=caption,
            parse_mode="Markdown",
            reply_markup=kb,
        )
    else:
        text = update.message.text or ""
        await ctx.bot.send_message(
            chat_id=MANAGER_CHAT_ID,
            text=f"{header}\n\n💬 {text}",
            parse_mode="Markdown",
            reply_markup=kb,
        )

    await update.message.reply_text(
        "✅ Ваше обращение принято. Менеджер ответит вам в ближайшее время."
    )
    log.info("support: user=%s sent %s", uid, "photo" if photo_id else "text")


# ---------------------------------------------------------------------------
# Менеджер нажал кнопку (выбрал пользователя)
# ---------------------------------------------------------------------------

async def on_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()

    if not query.data.startswith("reply:"):
        return

    target_uid   = int(query.data.split(":")[1])
    manager_chat = query.message.chat_id

    _replying[manager_chat] = target_uid
    label = _user_label(target_uid)

    await query.message.reply_text(
        f"✏️ Вы пишете ответ пользователю {label}.\n"
        f"Отправьте текст или фото — оно будет переслано ему."
    )


# ---------------------------------------------------------------------------
# Менеджер отправляет ответ (текст или фото)
# ---------------------------------------------------------------------------

async def _on_manager_reply(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    manager_chat = update.effective_chat.id

    if manager_chat not in _replying:
        kb = _keyboard()
        if kb:
            await update.message.reply_text("Выберите пользователя для ответа:", reply_markup=kb)
        else:
            await update.message.reply_text("✅ Активных обращений нет.")
        return

    target_uid = _replying.pop(manager_chat)
    photo_id   = _get_photo_file_id(update.message)

    try:
        if photo_id:
            manager_caption = update.message.caption or ""
            caption = f"💬 *Ответ от службы поддержки:*\n\n{manager_caption}" if manager_caption else "💬 *Ответ от службы поддержки:*"
            await ctx.bot.send_photo(
                chat_id=target_uid,
                photo=photo_id,
                caption=caption,
                parse_mode="Markdown",
            )
        else:
            text = update.message.text or ""
            await ctx.bot.send_message(
                chat_id=target_uid,
                text=f"💬 *Ответ от службы поддержки:*\n\n{text}",
                parse_mode="Markdown",
            )

        _pending.pop(target_uid, None)
        await update.message.reply_text(f"✅ Ответ отправлен пользователю {target_uid}.")
        log.info("support: manager replied to user=%s (%s)", target_uid, "photo" if photo_id else "text")

        kb = _keyboard()
        if kb:
            await update.message.reply_text("Другие активные обращения:", reply_markup=kb)

    except Exception as exc:
        log.error("support: failed to reply to user=%s: %s", target_uid, exc)
        _replying[manager_chat] = target_uid
        await update.message.reply_text(f"❌ Ошибка отправки пользователю {target_uid}:\n{exc}")


# ---------------------------------------------------------------------------
# Запуск
# ---------------------------------------------------------------------------

def main() -> None:
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(
        (filters.TEXT | filters.PHOTO) & ~filters.COMMAND,
        on_user_message,
    ))
    log.info("Support bot polling started (manager_chat=%s)", MANAGER_CHAT_ID)
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
