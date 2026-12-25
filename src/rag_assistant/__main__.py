"""Единая точка запуска компонентов RAG-ассистента."""

import argparse
from collections.abc import Callable


def _run_cache() -> None:
    from .cache import SQLiteAnswerCache

    cache = SQLiteAnswerCache()

    def show_statistics() -> None:
        statistics = cache.get_statistics()
        print(
            "\nСтатистика кеша: "
            f"записей — {statistics.entry_count}, "
            f"попаданий — {statistics.hits}, "
            f"промахов — {statistics.misses}, "
            f"hit rate — {statistics.hit_rate:.1%}, "
            f"размер БД — {statistics.database_size_bytes} байт."
        )

    print(
        "Кеш ответов. Введите вопрос для поиска, 'stats' для статистики, "
        "'clear' для очистки, 'exit' для выхода."
    )
    show_statistics()
    while True:
        command = input("\nКеш: ").strip()
        if command.lower() in {"exit", "quit", "выход"}:
            show_statistics()
            return
        if command.lower() == "clear":
            cache.clear()
            print("Кеш очищен.")
            continue
        if command.lower() == "stats":
            show_statistics()
            continue
        if not command:
            continue

        answer = cache.get(command)
        print(answer if answer is not None else "Ответа в кеше нет.")


def _run_chunking() -> None:
    from .chunking import chunk_documents

    documents = chunk_documents()
    for source, chunks in documents:
        print(f"\n=== Документ: {source} ===")
        if not chunks:
            print("Текст пустой, чанки не созданы.")
            continue
        for index, chunk in enumerate(chunks, start=1):
            print(f"\n--- Чанк {index} ({len(chunk)} символов) ---\n{chunk}")


def _run_assistant() -> None:
    from .pipeline import answer_question

    print("RAG-ассистент готов. Для выхода введите 'exit'.")
    while True:
        question = input("\nВопрос: ").strip()
        if question.lower() in {"exit", "quit", "выход"}:
            return
        if question:
            print(f"\n{answer_question(question)}")


def _run_ragas() -> None:
    from evaluation.evaluate_rag import evaluate_rag_system

    evaluate_rag_system()


def _run_ingestion() -> None:
    from .ingestion import ingest_documents

    indexed_count = ingest_documents()
    print(f"Проиндексировано чанков: {indexed_count}")


def _run_freshness() -> None:
    from .cli import run_freshness

    run_freshness()


def _sync_knowledge_file():
    """Скачивает Excel-базу знаний по публичной ссылке Google."""
    from .config import DRIVE_CACHE_DIR, KNOWLEDGE_SHEET_ID
    from .drive.public_provider import PublicDriveProvider
    from .drive.sync import DriveSync

    if not KNOWLEDGE_SHEET_ID:
        raise RuntimeError(
            "KNOWLEDGE_SHEET_ID не задан. Укажите идентификатор таблицы в .env."
        )
    sync = DriveSync(PublicDriveProvider(), DRIVE_CACHE_DIR)
    return sync.sync_spreadsheet(KNOWLEDGE_SHEET_ID, "03_База_знаний.xlsx")


def _run_knowledge_inspect() -> None:
    """Скачивает базу знаний и печатает фактическую структуру листов."""
    from .drive.public_provider import DriveError
    from .knowledge.excel_reader import inspect_workbook
    from .knowledge.inspection import format_workbook_inspection

    try:
        result = _sync_knowledge_file()
    except DriveError as exc:
        print(f"Не удалось получить файл базы знаний: {exc}")
        return

    print(f"Источник: {result.message}")
    print(f"Локальная копия: {result.path}")
    print(f"SHA-256: {result.sha256}")
    print()
    print(format_workbook_inspection(inspect_workbook(result.path)))


def _run_knowledge_sync() -> None:
    """Скачивает базу знаний, системный промпт и бриф, затем индексирует строки."""
    from .config import BRIEF_DOC_ID, DRIVE_CACHE_DIR, PROMPT_DOC_ID
    from .drive.public_provider import DriveError, PublicDriveProvider
    from .drive.sync import DriveSync
    from .knowledge.indexer import index_knowledge

    try:
        source = _sync_knowledge_file()
    except DriveError as exc:
        print(f"Не удалось получить базу знаний: {exc}")
        return
    print(f"База знаний: {source.message}")

    documents = (
        (PROMPT_DOC_ID, "system_prompt", "Системный промпт"),
        (BRIEF_DOC_ID, "brief", "Бриф проекта"),
    )
    if any(doc_id for doc_id, _name, _label in documents):
        document_sync = DriveSync(PublicDriveProvider(), DRIVE_CACHE_DIR)
        for doc_id, name, label in documents:
            if not doc_id:
                continue
            try:
                document = document_sync.sync_document(doc_id, name)
            except DriveError as exc:
                print(f"{label}: не удалось получить ({exc})")
                continue
            print(f"{label}: {document.message}")

    info = index_knowledge(source.path)
    print()
    print(f"Версия базы: {info.knowledge_version[:16]}…")
    if info.changed:
        print(
            f"Обновлено чанков: {info.embedded}, удалено устаревших: {info.deleted}, "
            f"без изменений: {info.unchanged}"
        )
    else:
        print("Содержательных изменений нет: новые эмбеддинги не создавались.")
    print(
        f"Чанков в базе: {info.total_chunks} "
        f"(атомарных {info.row_chunks}, агрегированных {info.aggregate_chunks})"
    )
    for sheet in info.sheets:
        print(f"  {sheet.title}: строк {sheet.rows}, чанков {sheet.chunks}")
    for warning in info.warnings:
        print(f"  ! {warning}")


def _run_knowledge_stats() -> None:
    """Печатает статистику проиндексированной базы знаний."""
    from .drive.public_provider import DriveError
    from .knowledge.indexer import describe_index
    from .knowledge.stats import compute_stats, format_stats

    try:
        source = _sync_knowledge_file()
    except DriveError as exc:
        print(f"Не удалось получить базу знаний: {exc}")
        return

    info = describe_index(source.path, "03_База_знаний.xlsx")
    statistics = compute_stats(info)
    print(format_stats(statistics, info))



def _run_registry_import() -> None:
    """Импортирует реестр публикаций и планы из Excel в локальный SQLite."""
    from .config import DRIVE_CACHE_DIR
    from .content.registry import ContentRegistry
    from .content.registry_import import (
        import_plans,
        import_publications,
        prune_publications,
    )

    path = DRIVE_CACHE_DIR / "03_База_знаний.xlsx"
    if not path.is_file():
        print("Локальной копии базы нет. Сначала выполните knowledge-sync.")
        return

    registry = ContentRegistry()
    publications = import_publications(path, registry)
    plans = import_plans(path, registry)
    removed = prune_publications(path, registry)
    print(f"Импортировано публикаций: {publications}")
    print(f"Импортировано планов: {plans}")
    print(f"Удалено записей, исчезнувших из листа: {removed}")
    print(f"Всего публикаций в локальном реестре: {len(registry.publications())}")


def _run_registry_check(query: str) -> None:
    """Проверяет антиповторы по локальному реестру публикаций."""
    from .content.duplicates import (
        EMPTY_REGISTRY_WARNING,
        PublicationCandidate,
        find_duplicates,
    )
    from .content.registry import ContentRegistry

    registry = ContentRegistry()
    if registry.is_empty():
        print(EMPTY_REGISTRY_WARNING)
        return
    if not query.strip():
        print("Укажите тему для проверки: registry-check --query \"тема\"")
        return

    matches = find_duplicates(
        [PublicationCandidate(topic=query)], registry
    )
    if not matches:
        print(f"Повторов для темы «{query}» за 30 дней не найдено.")
        return
    for match in matches:
        print(
            f"Повтор: {match.reason} "
            f"(публикация {match.publication.post_id}, "
            f"дата {match.publication.published_at}, score={match.score:.2f})"
        )



def _run_media_inspect() -> None:
    """Показывает реестр медиа из Excel: записи, ссылки и предупреждения."""
    from .content.media_bank import (
        DEFAULT_MEDIA_REGISTRY,
        format_media_inspection,
        load_media_index,
    )

    try:
        index = load_media_index(DEFAULT_MEDIA_REGISTRY)
    except FileNotFoundError as exc:
        print(f"{exc}\nСначала выполните knowledge-sync или knowledge-inspect.")
        return
    print(format_media_inspection(index))


def _run_media_sync() -> None:
    """Раскрывает папки Диска из реестра медиа и скачивает изображения в кеш."""
    from .content.media_bank import (
        DEFAULT_MEDIA_REGISTRY,
        MEDIA_CACHE_DIR,
        MediaResolver,
        format_media_sync,
        load_media_index,
    )
    from .drive.public_provider import PublicDriveProvider

    try:
        index = load_media_index(DEFAULT_MEDIA_REGISTRY)
    except FileNotFoundError as exc:
        print(f"{exc}\nСначала выполните knowledge-sync или knowledge-inspect.")
        return
    resolver = MediaResolver(
        index, provider=PublicDriveProvider(), cache_dir=MEDIA_CACHE_DIR
    )
    report = resolver.sync()
    print(format_media_sync(report))


def _run_schedule_inspect() -> None:
    """Показывает структуру таблицы расписания и словарь локация → филиал."""
    from .schedule import (
        ScheduleError,
        format_schedule_inspection,
        inspect_schedule,
    )

    try:
        inspection = inspect_schedule()
    except ScheduleError as exc:
        print(str(exc))
        return
    print(format_schedule_inspection(inspection))


def _run_schedule_sync() -> None:
    """Скачивает таблицу расписания и сохраняет локальную копию."""
    from .schedule import ScheduleError, format_schedule_sync, load_schedule

    try:
        data = load_schedule(force=True)
    except ScheduleError as exc:
        print(str(exc))
        return
    print(format_schedule_sync(data))


def _run_chat() -> None:
    """Консольный контент-ассистент с шестью режимами."""
    from .content.chat import run_chat

    run_chat()


def _run_bot() -> None:
    """Запускает Telegram-бота (long polling)."""
    from .bot.app import run_bot

    run_bot()


def _run_all() -> None:
    actions: dict[str, tuple[str, Callable[[], None]]] = {
        "1": ("Кеш ответов", _run_cache),
        "2": ("Чанкинг текста", _run_chunking),
        "3": ("RAG-ассистент", _run_assistant),
        "4": ("Оценка RAGAS", _run_ragas),
        "5": ("Индексация документов", _run_ingestion),
        "6": ("Инспекция базы знаний", _run_knowledge_inspect),
        "7": ("Синхронизация базы знаний", _run_knowledge_sync),
        "8": ("Статистика базы знаний", _run_knowledge_stats),
        "9": ("Контент-ассистент", _run_chat),
        "10": ("Telegram-бот", _run_bot),
        "11": ("Свежесть индекса", _run_freshness),
    }
    print("RAG-ассистент: кеш, чанкинг, ассистент, RAGAS, индексация и база знаний.")
    while True:
        print(
            "\n1. Кеш  2. Чанкинг  3. Ассистент  4. RAGAS  5. Индексация"
            "  6. Инспекция  7. Синхронизация  8. Статистика  9. Контент"
            "  10. Бот  11. Свежесть  0. Выход"
        )
        choice = input("Выберите режим: ").strip()
        if choice == "0":
            return
        action = actions.get(choice)
        if action is None:
            print("Неизвестный режим.")
            continue
        print(f"\n--- {action[0]} ---")
        action[1]()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Запуск компонентов RAG-ассистента по отдельности или через общее меню."
    )
    parser.add_argument(
        "mode",
        nargs="?",
        choices=(
            "cache",
            "chunking",
            "assistant",
            "ragas",
            "ingest",
            "freshness",
            "knowledge-inspect",
            "knowledge-sync",
            "knowledge-stats",
            "registry-import",
            "registry-check",
            "media-inspect",
            "media-sync",
            "schedule-inspect",
            "schedule-sync",
            "chat",
            "bot",
            "generate-post",
            "validate-post",
            "approve-post",
            "all",
        ),
        default="all",
        help="режим запуска (по умолчанию: all)",
    )
    parser.add_argument(
        "--query",
        default="",
        help="тема для проверки антиповторов (режим registry-check)",
    )
    parser.add_argument("--plan-id", default="", help="plan_id для generate-post")
    parser.add_argument(
        "--publication-id",
        default="",
        help="publication_id для validate-post/approve-post",
    )
    parser.add_argument(
        "--platform",
        default="Telegram",
        help="платформа для generate-post",
    )
    parser.add_argument(
        "--free-slots",
        action="store_true",
        help=(
            "generate-post: собрать «Свободные окошки»: Бабушкинская — "
            "отчёт по занятости, Беляево — таблица расписания"
        ),
    )
    parser.add_argument(
        "--date",
        default="",
        help="дата публикации для generate-post --free-slots (ГГГГ-ММ-ДД)",
    )
    parser.add_argument(
        "--schedule",
        default="",
        help=(
            "путь к JSON отчёта по занятости для Бабушкинской "
            "(по умолчанию data/free_slots/schedule.json)"
        ),
    )
    args = parser.parse_args()
    if args.mode == "registry-check":
        _run_registry_check(args.query)
        return
    if args.mode == "generate-post":
        from .cli import run_generate_free_slots_post, run_generate_post

        if args.free_slots:
            run_generate_free_slots_post(
                args.date or None, args.schedule or None, args.platform
            )
        else:
            run_generate_post(args.plan_id or None, args.platform)
        return
    if args.mode in {"validate-post", "approve-post"}:
        if not args.publication_id:
            parser.error("Укажите --publication-id.")
        from .cli import run_approve_post, run_validate_post

        if args.mode == "validate-post":
            run_validate_post(args.publication_id)
        else:
            run_approve_post(args.publication_id)
        return
    actions: dict[str, Callable[[], None]] = {
        "cache": _run_cache,
        "chunking": _run_chunking,
        "assistant": _run_assistant,
        "ragas": _run_ragas,
        "ingest": _run_ingestion,
        "freshness": _run_freshness,
        "knowledge-inspect": _run_knowledge_inspect,
        "knowledge-sync": _run_knowledge_sync,
        "knowledge-stats": _run_knowledge_stats,
        "registry-import": _run_registry_import,
        "media-inspect": _run_media_inspect,
        "media-sync": _run_media_sync,
        "schedule-inspect": _run_schedule_inspect,
        "schedule-sync": _run_schedule_sync,
        "chat": _run_chat,
        "bot": _run_bot,
        "all": _run_all,
    }
    actions[args.mode]()


if __name__ == "__main__":
    main()
