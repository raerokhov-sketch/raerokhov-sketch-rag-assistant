"""Запуск Telegram-бота через long polling.

Бот не публикует контент, не пишет в Google Sheets и не генерирует изображения.
"""

import time
from pathlib import Path

from ..config import (
    ALLOWED_TELEGRAM_USER_IDS,
    PUBLISH_DRY_RUN,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_POLL_TIMEOUT,
    VISUAL_GATE,
)
from ..content import alcohol
from ..content.contacts import prepare_for_send
from .access import AccessGuard, parse_allowed_user_ids, startup_messages
from .client import TelegramClient, TelegramError
from .handlers import (
    TelegramBot,
    _default_media_resolver,
    _default_plan_edit_llm,
    _default_writer,
)


def _send_photos(client: TelegramClient, message) -> None:
    """Отправляет приложенные к ответу изображения (одно или альбомом)."""
    photos = [
        str(item)
        for item in (getattr(message, "photo_paths", ()) or ())
        if Path(str(item)).is_file()
    ]
    if not photos:
        return
    try:
        if len(photos) == 1:
            client.send_photo(message.chat_id, photos[0])
        else:
            client.send_media_group(message.chat_id, photos)
    except TelegramError as exc:
        print(f"Не удалось отправить изображение: {exc}")


def run_bot(
    client: TelegramClient | None = None,
    bot: TelegramBot | None = None,
    *,
    poll_timeout: int | None = None,
    allowed_user_ids=None,
    enforce_access: bool | None = None,
) -> None:
    """Запускает цикл получения обновлений и отправки ответов.

    Доступ закрыт по умолчанию: ``ALLOWED_TELEGRAM_USER_IDS`` (или
    ``allowed_user_ids``) задаёт список id; пустой список — бот молчит.
    Проверка стоит здесь, на транспортном слое, до разбора апдейта, чтобы
    чужие сообщения не тратили деньги на модель и не попадали в лог текстом.
    ``enforce_access`` по умолчанию включён для штатного запуска (``bot=None``);
    при явно переданном ``bot`` (тесты, встраивание) проверку можно включить
    принудительно.
    """
    raw_allowed = (
        ALLOWED_TELEGRAM_USER_IDS if allowed_user_ids is None else allowed_user_ids
    )
    ids, issues = parse_allowed_user_ids(raw_allowed)
    for issue in issues:
        print(issue)
    for line in startup_messages(ids):
        print(line)
    warning = alcohol.startup_warning()
    if warning:
        print(warning)
    # Справочник YClients из папки экспорта (если YCLIENTS_EXPORT_DIR задан):
    # только имена/должности сотрудников, персональные данные не печатаются.
    try:
        from ..content.yclients_export import warm_export_cache

        print(warm_export_cache())
    except Exception as exc:  # справочник не должен мешать запуску бота
        print(f"YClients: справочник экспорта не загружен ({exc.__class__.__name__}).")
    injected_bot = bot is not None
    if client is None:
        if not TELEGRAM_BOT_TOKEN:
            raise SystemExit(
                "TELEGRAM_BOT_TOKEN не задан. Укажите токен в .env."
            )
        client = TelegramClient(TELEGRAM_BOT_TOKEN)
    if bot is None:
        bot = TelegramBot(
            allowed_user_ids=ids,
            writer_factory=_default_writer,
            plan_edit_llm_factory=_default_plan_edit_llm,
            visual_gate=VISUAL_GATE,
            media_resolver_factory=_default_media_resolver,
            voice_fetcher_factory=lambda: client,
            publish_client=client,
            publish_dry_run=PUBLISH_DRY_RUN,
        )

    guard_enabled = (not injected_bot) if enforce_access is None else bool(enforce_access)
    guard = AccessGuard(allowed_ids=ids) if guard_enabled else None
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
                if guard is not None and not guard.allows(update):
                    # Полное молчание для чужих: ни текста, ни обращения к модели.
                    # На callback — пустой ответ без текста, чтобы не висел индикатор.
                    if isinstance(callback, dict) and callback.get("id"):
                        try:
                            client.answer_callback_query(str(callback["id"]))
                        except TelegramError:
                            pass
                    guard.log_denied(update)
                    continue
                if isinstance(callback, dict) and callback.get("id"):
                    try:
                        client.answer_callback_query(str(callback["id"]))
                    except TelegramError:
                        pass
                for message in bot.handle(update):
                    photos = [
                        str(item)
                        for item in (getattr(message, "photo_paths", ()) or ())
                        if Path(str(item)).is_file()
                    ]
                    if getattr(message, "photo_caption", False) and len(photos) == 1:
                        # «Запишись: <url>» → «Запишись» + сущность text_link.
                        caption, caption_entities = prepare_for_send(message.text)
                        photo_kwargs: dict = {}
                        if caption_entities:
                            photo_kwargs["caption_entities"] = caption_entities
                        try:
                            client.send_photo(
                                message.chat_id,
                                photos[0],
                                caption=caption,
                                **photo_kwargs,
                            )
                        except TelegramError as exc:
                            print(f"Не удалось отправить изображение: {exc}")
                            fallback_kwargs: dict = {
                                "reply_markup": message.reply_markup
                            }
                            if caption_entities:
                                fallback_kwargs["entities"] = caption_entities
                            try:
                                client.send_message(
                                    message.chat_id, caption, **fallback_kwargs
                                )
                            except TelegramError as fallback_exc:
                                print(
                                    f"Не удалось отправить сообщение: {fallback_exc}"
                                )
                        continue
                    text, entities = prepare_for_send(message.text)
                    try:
                        text_kwargs: dict = {"reply_markup": message.reply_markup}
                        if entities:
                            text_kwargs["entities"] = entities
                        client.send_message(message.chat_id, text, **text_kwargs)
                    except TelegramError as exc:
                        print(f"Не удалось отправить сообщение: {exc}")
                        continue
                    _send_photos(client, message)
    except KeyboardInterrupt:
        print("\nБот остановлен.")
