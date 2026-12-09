"""Запуск Telegram-бота через long polling.

Бот не публикует контент, не пишет в Google Sheets и не генерирует изображения.
"""

import time

from ..config import (
    TELEGRAM_ALLOWED_USER_IDS,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_POLL_TIMEOUT,
)
from .client import TelegramClient, TelegramError
from .handlers import TelegramBot, _default_plan_edit_llm, _default_writer


def run_bot(
    client: TelegramClient | None = None,
    bot: TelegramBot | None = None,
    *,
    poll_timeout: int | None = None,
) -> None:
    """Запускает цикл получения обновлений и отправки ответов."""
    if client is None:
        if not TELEGRAM_BOT_TOKEN:
            raise SystemExit(
                "TELEGRAM_BOT_TOKEN не задан. Укажите токен в .env."
            )
        client = TelegramClient(TELEGRAM_BOT_TOKEN)
    if bot is None:
        bot = TelegramBot(
            allowed_user_ids=TELEGRAM_ALLOWED_USER_IDS,
            writer_factory=_default_writer,
            plan_edit_llm_factory=_default_plan_edit_llm,
        )

    timeout = poll_timeout or TELEGRAM_POLL_TIMEOUT
    offset: int | None = None
    print("Telegram-бот запущен. Публикаций нет: только черновики и проверка.")
    try:
        while True:
            try:
                updates = client.get_updates(offset, poll_timeout=timeout)
            except TelegramError as exc:
                print(f"Ошибка получения обновлений: {exc}")
                time.sleep(3)
                continue

            for update in updates:
                offset = int(update.get("update_id", 0)) + 1
                callback = update.get("callback_query")
                if isinstance(callback, dict) and callback.get("id"):
                    try:
                        client.answer_callback_query(str(callback["id"]))
                    except TelegramError:
                        pass
                for message in bot.handle(update):
                    try:
                        client.send_message(
                            message.chat_id,
                            message.text,
                            reply_markup=message.reply_markup,
                        )
                    except TelegramError as exc:
                        print(f"Не удалось отправить сообщение: {exc}")
    except KeyboardInterrupt:
        print("\nБот остановлен.")
