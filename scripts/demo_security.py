"""Демонстрация этапа «Безопасность и свободные окошки».

Запуск:
    python scripts/demo_security.py
"""

from __future__ import annotations

import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from rag_assistant.cache import SQLiteAnswerCache  # noqa: E402
from rag_assistant.content.assistant import ContentAssistant  # noqa: E402
from rag_assistant.content.duplicates import (  # noqa: E402
    EMPTY_REGISTRY_WARNING,
    PublicationCandidate,
    find_duplicates,
)
from rag_assistant.content.entities import replace_unknown_entities  # noqa: E402
from rag_assistant.content.registry import ContentRegistry, Publication  # noqa: E402
from rag_assistant.content.safety import sanitize_text  # noqa: E402
from rag_assistant.content.validators import validate_visuals  # noqa: E402
from rag_assistant.knowledge.locations import LOCATION_TK, LOCATION_ZH_L  # noqa: E402

BLOCKS: list[str] = []


def section(title: str) -> None:
    BLOCKS.extend(["", "=" * 70, title, "=" * 70])


def show(label: str, text: str, limit: int = 1500) -> None:
    trimmed = text if len(text) <= limit else text[:limit].rstrip() + "\n…"
    BLOCKS.extend([f"\n--- {label} ---", trimmed])


def main() -> None:
    temporary = tempfile.TemporaryDirectory()
    root = Path(temporary.name)
    registry = ContentRegistry(root / "registry.sqlite3")
    registry.add_publication(
        Publication(
            post_id="demo-1",
            published_at=(date.today() - timedelta(days=3)).isoformat(),
            location_id=LOCATION_TK,
            platform="Telegram",
            format="Пост",
            topic="Уход за волосами зимой",
            title="Зимний уход",
            cta="Запишитесь в Telegram",
            hashtags="#БьютиМенжинского",
        )
    )
    assistant = ContentAssistant(
        cache=SQLiteAnswerCache(root / "cache.sqlite3"),
        registry=registry,
    )

    section("1. Пост «Свободные окошки»")
    reply = assistant.post(
        LOCATION_TK,
        "Свободные окошки: сегодня есть удобные окна на уходовые процедуры "
        "и маникюр.",
        "нейтральный фон без людей",
    )
    show(f"Статус: {reply.status}", reply.render())

    section("2. План на день (свободные окошки ежедневно)")
    show("План на 1 день", assistant.plan(LOCATION_TK, date.today(), 1).text)

    section("3. План на неделю для «Точки Красоты»")
    show("План на 7 дней", assistant.plan(LOCATION_TK, date.today(), 7).text)

    section("4. Блокировка выдуманного товара")
    result = replace_unknown_entities(
        "Попробуйте свежие креветки\nИСПОЛЬЗОВАННЫЕ_ПОЗИЦИИ: Свежие креветки",
        ["Опарыш белый", "IPA Starovar", "Раки живые крупные"],
        ["рыбалка", "розлив", "раки"],
    )
    show("Текст после сверки", result.text)
    show("Правки", "\n".join(result.fixes) or "нет")

    section("5. Блокировка визуала «до/после»")
    issues = validate_visuals("Визуал: фото до/после окрашивания")
    show(
        "Замечания",
        "\n".join(f"[{i.severity}] {i.message}" for i in issues) or "нет",
    )

    section("6. Замена «в наличии»")
    sanitized = sanitize_text(
        "Пиво есть в наличии каждый день.", location_id=LOCATION_ZH_L
    )
    show("Текст после правки", sanitized.text)
    show("Правки", "\n".join(sanitized.fixes) or "нет")

    section("7. Антиповтор при заполненном реестре")
    matches = find_duplicates(
        [PublicationCandidate(topic="Уход за волосами зимой", format="Пост")],
        registry,
    )
    show(
        "Найденные повторы",
        "\n".join(f"{m.reason} (score={m.score:.2f})" for m in matches) or "нет",
    )

    section("8. Предупреждение при пустом реестре")
    empty_registry = ContentRegistry(root / "empty.sqlite3")
    empty_assistant = ContentAssistant(
        cache=SQLiteAnswerCache(root / "empty_cache.sqlite3"),
        registry=empty_registry,
    )
    quick_reply = empty_assistant.quick(LOCATION_TK, "Идеи про уход за волосами")
    show(
        "Ответ",
        f"{quick_reply.text[:400]}\n\n"
        f"Предупреждение в статусе: {EMPTY_REGISTRY_WARNING}",
    )

    report = "\n".join(BLOCKS)
    print(report)
    output_path = PROJECT_ROOT / "storage" / "demo_security.txt"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report, encoding="utf-8")
    print(f"\nОтчёт сохранён: {output_path}")
    temporary.cleanup()


if __name__ == "__main__":
    main()
