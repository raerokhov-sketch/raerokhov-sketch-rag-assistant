"""Единая карточка «Свободные окошки»: ai, plain и photo (запуск 12В).

Все три пути бота — первая картинка, «Другая картинка» и регенерация — строят
карточку этой функцией ``build_slots_card``, поэтому не бывает пути без списка
слотов и не бывает дубля «панель поверх AI-карточки».

Режимы:

* ``ai`` — модель рисует карточку по дословным строкам данных слотов; бот не
  накладывает панель, добавляет только плашку, логотип бренда и блок контактов
  из профиля локации. Цифры и имена проверяются
  ``visual_text_check.verify_slots_card``: при расхождении карточка
  перегенерируется до ``max_retries`` раз, затем используется точная plain-карточка;
* ``plain`` — карточка целиком рисуется Pillow (градиент бренда, логотип,
  плашка, панель со списком и контакты), обращения к модели нет;
* ``photo`` — фон от модели плюс панель и контакты бота (поведение запуска 12А).

Пожелание по стилю (``visual_wish``) попадает в промпт только как оформление и
не может изменить строки карточки.

Контакты (адрес, телефон, Telegram, онлайн-запись и часы работы) всегда приходят
из профиля локации и рисуются ботом — модель их не придумывает.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from pathlib import Path

from ..config import story_account as location_story_account
from . import slots_card, story_links, visual_text_check
from .branding import apply_brand
from .contacts import contacts_from_profile
from .facts import collect_profile
from .safety import FREE_SLOTS_FORMAT
from .visuals import build_slots_card_prompt, size_for_format

logger = logging.getLogger(__name__)

SLOTS_MODE_AI = "ai"
SLOTS_MODE_PLAIN = "plain"
SLOTS_MODE_PHOTO = "photo"
SLOTS_MODES = (SLOTS_MODE_AI, SLOTS_MODE_PLAIN, SLOTS_MODE_PHOTO)

AI_FALLBACK_TEXT = "ИИ-карточка исказила время, подготовлена точная карточка"
AI_UNVERIFIED_LINE = "Сверьте время на картинке с текстом поста"
AI_UNVERIFIED_PLAIN_TEXT = (
    "Проверить цифры на ИИ-карточке не удалось, подготовлена точная карточка"
)
EXPECTED_SLOTS_PREFIX = "Ожидаемые окошки:"
DEFAULT_RETRIES = 2
MISSING_TIME_WARNING = (
    "Время подготовки окон неизвестно: на карточке только строка актуальности."
)


def story_meta(
    location_id: str, contacts, prepared_at=None
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Ссылки активных областей сторис и предупреждения администратору.

    Ссылки собираются из строк контактов (профиль локации) и настроек
    ``STORY_LINK_*``; если локации нет в ``STORY_LINK_LOCATIONS``, ссылок нет и
    предупреждений о них тоже. Отдельное предупреждение — неизвестное время
    подготовки: тогда на карточке остаётся только строка актуальности.
    """
    urls = story_links.story_link_urls(contacts or (), location_id=location_id)
    warnings: list[str] = []
    if story_links.story_links_enabled(location_id):
        warnings.extend(story_links.missing_link_warnings(urls, contacts or ()))
    if prepared_at is None:
        warnings.append(MISSING_TIME_WARNING)
    return urls, tuple(warnings)


def with_story_links(draft, build: "SlotsCardBuild | None"):
    """Черновик с областями и аккаунтом сторис из построенной карточки."""
    if build is None:
        return draft
    return replace(
        draft,
        story_link_areas=tuple(build.story_link_areas),
        story_account=str(build.story_account or ""),
    )


class SlotsCardError(RuntimeError):
    """Карточку окошек собрать не удалось."""


@dataclass(frozen=True)
class SlotsCardBuild:
    """Готовая карточка: путь, режим, строки и что показать пользователю.

    ``story_link_areas`` — активные области сторис (телефон, Telegram,
    онлайн-запись) в долях 0..1 с ссылками; ``story_account`` — аккаунт из
    ``STORY_ACCOUNT_<LOCATION_ID>``; ``note_lines`` — строки актуальности под
    блоком контактов; ``admin_warnings`` — предупреждения администратору
    (нет времени подготовки, нет данных для активной ссылки).
    """

    path: Path
    mode: str
    source: Path | None
    lines: tuple[str, ...]
    expectation: slots_card.SlotsExpectation
    brand_applied: str = ""
    fallback: bool = False
    unverified: bool = False
    warning: str = ""
    contacts: tuple[str, ...] = ()
    note_lines: tuple[str, ...] = ()
    story_link_areas: tuple[dict, ...] = ()
    story_account: str = ""
    admin_warnings: tuple[str, ...] = ()


def resolve_mode(mode: str | None) -> str:
    """Режим карточки из настройки: неизвестное значение — ``ai``."""
    value = str(mode or "").strip().lower()
    return value if value in SLOTS_MODES else SLOTS_MODE_AI


def contacts_from_location(location_id: str) -> tuple[str, ...]:
    """Контакты карточки из профиля локации: адрес, телефон, Telegram, запись, часы.

    Профиль читается тем же кодом, что и контакты поста/сторис. Ошибка чтения не
    ломает карточку: список слотов остаётся, блок контактов просто не рисуется.
    """
    code = str(location_id or "").strip()
    if not code:
        return ()
    try:
        profile = collect_profile(code) or {}
    except Exception:  # noqa: BLE001 — без профиля карточка всё равно выйдет
        logger.warning("Контакты для карточки окошек недоступны.", exc_info=True)
        return ()
    contacts = contacts_from_profile(code, profile)
    hours = " ".join(str(profile.get("hours", "") or "").split())
    return slots_card.card_contact_lines(contacts, hours=hours)


def expected_slots_text(expectation: slots_card.SlotsExpectation) -> str:
    """Ожидаемый список слотов текстом — для предупреждения о непроверенной карточке."""
    lines = [str(line) for line in expectation.lines if str(line).strip()]
    return "\n".join([EXPECTED_SLOTS_PREFIX, *lines])


def _safe_verify(verifier, path: Path, expectation) -> bool | None:
    """Ответ проверки цифр; исключение проверки — ``None`` (не мешаем сценарию)."""
    try:
        verdict = verifier(path, expectation)
    except Exception:  # noqa: BLE001 — проверка не должна ломать карточку
        logger.warning("Проверка цифр AI-карточки упала.", exc_info=True)
        return None
    if verdict is True or verdict is False:
        return verdict
    return None


def _plain_card(
    draft,
    sections,
    expectation,
    location_id: str,
    output_dir,
    *,
    warning: str = "",
    unverified: bool = False,
    contacts: tuple[str, ...] = (),
    prepared_at=None,
) -> SlotsCardBuild:
    """Точная карточка Pillow: фирменный фон, плашка, панель, окна и контакты."""
    urls, admin_warnings = story_meta(location_id, contacts, prepared_at)
    card = slots_card.render_plain_slots_card(
        sections,
        location_id=location_id,
        name=str(getattr(draft, "publication_id", "") or "slots"),
        contacts_lines=contacts,
        output_dir=output_dir,
        story_links=urls,
        prepared_at=prepared_at,
    )
    return SlotsCardBuild(
        path=card.path,
        mode=SLOTS_MODE_PLAIN,
        source=card.source,
        lines=expectation.lines,
        expectation=expectation,
        fallback=bool(warning),
        unverified=unverified,
        warning=warning,
        contacts=tuple(card.contact_lines),
        note_lines=tuple(card.note_lines),
        story_link_areas=tuple(card.link_areas),
        story_account=location_story_account(location_id),
        admin_warnings=admin_warnings,
    )


def build_slots_card(
    draft,
    sections,
    *,
    mode: str = SLOTS_MODE_AI,
    source: str | Path | None = None,
    generator=None,
    verifier=None,
    visual_wish: str = "",
    location_id: str = "",
    output_dir: Path | str | None = None,
    brand_source: bool = False,
    contacts_lines: tuple[str, ...] | None = None,
    max_retries: int = DEFAULT_RETRIES,
    on_unverified: str = "warn",
    prepared_at=None,
) -> SlotsCardBuild:
    """Строит карточку окошек в нужном режиме — единственный путь к карточке.

    ``generator`` — ``callable(prompt: str | None)`` для ai/photo,
    ``verifier`` — ``callable(path, expected) -> True/False/None`` для ai.
    ``contacts_lines`` — строки контактов из профиля локации; ``None`` — взять
    из профиля по ``location_id``, пустая последовательность — не рисовать.
    ``prepared_at`` — момент подготовки материала (единая точка времени
    проекта): из него строка «Свободные окна сформированы на ЧЧ:ММ МСК».
    """
    resolved = resolve_mode(mode)
    expectation = slots_card.slots_expectation(sections)
    if not expectation.lines[1:]:
        raise SlotsCardError("В данных слотов нет ни одного окна для карточки.")
    where = str(getattr(draft, "location_id", "") or location_id or "")
    contacts = (
        contacts_from_location(where)
        if contacts_lines is None
        else tuple(str(line) for line in contacts_lines if str(line).strip())
    )

    if resolved == SLOTS_MODE_PLAIN:
        return _plain_card(
            draft,
            sections,
            expectation,
            where,
            output_dir,
            contacts=contacts,
            prepared_at=prepared_at,
        )

    if generator is None:
        raise SlotsCardError("Не задан генератор картинки для карточки окошек.")

    if resolved == SLOTS_MODE_PHOTO:
        base = Path(str(source)) if source else None
        brand_applied = ""
        if base is None:
            generated = generator(None)
            base = Path(str(getattr(generated, "path", generated)))
        elif brand_source:
            branded = apply_brand(str(base), where)
            if branded is not None:
                base = Path(str(branded.path))
                brand_applied = branded.method
        urls, admin_warnings = story_meta(where, contacts, prepared_at)
        card = slots_card.render_slots_card(
            base,
            sections,
            location_id=where,
            brand=False,
            contacts_lines=contacts,
            output_dir=output_dir,
            story_links=urls,
            prepared_at=prepared_at,
        )
        return SlotsCardBuild(
            path=card.path,
            mode=SLOTS_MODE_PHOTO,
            source=base,
            lines=expectation.lines,
            expectation=expectation,
            brand_applied=brand_applied,
            contacts=tuple(card.contact_lines),
            note_lines=tuple(card.note_lines),
            story_link_areas=tuple(card.link_areas),
            story_account=location_story_account(where),
            admin_warnings=admin_warnings,
        )

    if verifier is None:
        raise SlotsCardError("Не задана проверка цифр AI-карточки.")

    retries = max(0, int(max_retries))
    attempts = 0
    fix_note = ""
    verdict: bool | None = None
    generated_path: Path | None = None
    # Пустая зона внизу карточки = ровно та полоса, которую потом закрашивают
    # контакты бота: считаем её тем же кодом, что и отрисовку Pillow.
    zone_percent = slots_card.contacts_zone_percent(
        size_for_format(str(getattr(draft, "format", "") or FREE_SLOTS_FORMAT)),
        contacts,
    )
    while True:
        prompt = build_slots_card_prompt(
            draft,
            expectation.lines,
            visual_wish=visual_wish,
            fix_note=fix_note,
            contacts_zone_percent=zone_percent,
        )
        generated = generator(prompt)
        generated_path = Path(str(getattr(generated, "path", generated)))
        verdict = _safe_verify(verifier, generated_path, expectation)
        if verdict is not False or attempts >= retries:
            break
        attempts += 1
        fix_note = visual_text_check.slots_fix_note(expectation)

    if verdict is False:
        # Модель устойчиво путает времена: точная карточка вместо рискованной.
        return _plain_card(
            draft,
            sections,
            expectation,
            where,
            output_dir,
            warning=AI_FALLBACK_TEXT,
            contacts=contacts,
            prepared_at=prepared_at,
        )

    if verdict is None and str(on_unverified or "").strip().lower() == "plain":
        return _plain_card(
            draft,
            sections,
            expectation,
            where,
            output_dir,
            warning=AI_UNVERIFIED_PLAIN_TEXT,
            unverified=True,
            contacts=contacts,
            prepared_at=prepared_at,
        )

    if generated_path is None:  # защита: цикл всегда делает хотя бы одну генерацию
        raise SlotsCardError("AI-карточка не сгенерирована.")
    urls, admin_warnings = story_meta(where, contacts, prepared_at)
    card = slots_card.render_branded_slots_card(
        generated_path,
        where,
        output_dir=output_dir,
        contacts_lines=contacts,
        story_links=urls,
        prepared_at=prepared_at,
    )
    warning = ""
    if verdict is None:
        warning = f"{AI_UNVERIFIED_LINE}\n{expected_slots_text(expectation)}"
    return SlotsCardBuild(
        path=card.path,
        mode=SLOTS_MODE_AI,
        source=generated_path,
        lines=expectation.lines,
        expectation=expectation,
        brand_applied=card.brand_applied,
        unverified=verdict is None,
        warning=warning,
        contacts=contacts,
        note_lines=tuple(card.note_lines),
        story_link_areas=tuple(card.link_areas),
        story_account=location_story_account(where),
        admin_warnings=admin_warnings,
    )

