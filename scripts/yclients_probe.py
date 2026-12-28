"""Зондирующий скрипт YClients: один запрос сотрудников и времён на дату.

Запускает владелец вручную::

    .\\.venv\\Scripts\\python.exe scripts\\yclients_probe.py --location TK_BB

Настройки берутся только из окружения (``.env``): ``YCLIENTS_PARTNER_TOKEN``,
необязательный ``YCLIENTS_USER_TOKEN``, ``YCLIENTS_COMPANY_ID_<LOCATION_ID>``,
необязательный ``YCLIENTS_SERVICE_IDS_<LOCATION_ID>``. Скрипт делает по одному
запросу ``book_staff`` и ``book_times`` для каждого сотрудника и печатает
МАСКИРОВАННУЮ сводку: сколько сотрудников, должности, количество времён у
каждого, первые три времени. Токены и полные ответы не печатаются, имена
сотрудников маскируются («Ан***»).
"""

from __future__ import annotations

import argparse
import sys
from datetime import date

from rag_assistant import config
from rag_assistant.content import yclients_client, yclients_slots
from rag_assistant.knowledge.locations import canonical_location_id

DEFAULT_LOCATION = "TK_BB"
PREVIEW_TIMES = 3


def mask_name(value: str) -> str:
    """Маска имени: первые три символа и «***» (персональные данные)."""
    text = " ".join(str(value or "").split())
    if not text:
        return "***"
    return f"{text[:3]}***"


def format_minutes(minutes: int) -> str:
    """Минуты от начала суток → «ЧЧ:ММ»."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Сводка YClients по сотрудникам и свободным временам."
    )
    parser.add_argument(
        "--location",
        default=DEFAULT_LOCATION,
        help=f"код локации бота (по умолчанию {DEFAULT_LOCATION})",
    )
    parser.add_argument(
        "--date",
        default="",
        help="дата ГГГГ-ММ-ДД (по умолчанию сегодня по Москве)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    location_id = str(args.location or DEFAULT_LOCATION).strip().upper()
    company_id = yclients_slots.company_id_for(location_id)
    service_ids = config.yclients_service_ids(location_id)
    if not config.yclients_partner_token():
        print(
            "YClients: не задан YCLIENTS_PARTNER_TOKEN в .env — запрос невозможен."
        )
        return 2
    if not company_id:
        print(
            f"YClients: не задан YCLIENTS_COMPANY_ID_{canonical_location_id(location_id)}"
            " в .env — запрос невозможен."
        )
        return 2
    if args.date:
        try:
            day = date.fromisoformat(str(args.date).strip())
        except ValueError:
            print(f"Некорректная дата: {args.date!r}. Ожидается ГГГГ-ММ-ДД.")
            return 2
    else:
        from rag_assistant.content.post_source import project_today

        day = project_today()

    print(f"Локация: {location_id}, филиал: {company_id}, дата: {day:%d.%m.%Y}")
    print(
        "Фильтр услуг: "
        + (", ".join(str(value) for value in service_ids) if service_ids else "нет")
    )
    try:
        client = yclients_client.build_client()
        staff = client.book_staff(company_id, day)
    except yclients_client.YClientsError as exc:
        print(f"YClients: запрос сотрудников не выполнен ({exc.kind}).")
        return 1
    if not staff:
        print(
            "YClients: список сотрудников пуст — проверьте "
            f"YCLIENTS_COMPANY_ID_{canonical_location_id(location_id)}."
        )
        return 1
    print(f"Сотрудников в ответе: {len(staff)}")
    with_times = 0
    try:
        for index, member in enumerate(staff, start=1):
            print(
                f"  {index}. {mask_name(member.name)} · "
                f"{member.position or 'должность не указана'} · "
                f"онлайн-запись: {'да' if member.online_booking else 'нет'}"
            )
            times = client.book_times(
                company_id, member.staff_id, day, service_ids=service_ids
            )
            if times:
                with_times += 1
            preview = ", ".join(format_minutes(value) for value in times[:PREVIEW_TIMES])
            print(
                f"     времён: {len(times)}"
                + (f" · первые: {preview}" if preview else "")
            )
    except yclients_client.YClientsError as exc:
        print(f"YClients: запрос времён не выполнен ({exc.kind}).")
        return 1
    print(f"Сотрудников со свободными временами: {with_times} из {len(staff)}")
    if not with_times and not service_ids:
        print(
            "Подсказка: пусто у всех при непустом списке — проверьте "
            "YCLIENTS_SERVICE_IDS_<LOCATION_ID>."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
