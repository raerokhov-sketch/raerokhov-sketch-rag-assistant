"""Разбор источника «Готового поста» и выбор строк листа 12."""

from datetime import date, datetime, timezone

from rag_assistant.content.post_source import (
    POST_SOURCE_IDEA,
    POST_SOURCE_PLAN,
    POST_SOURCE_UNSUPPORTED,
    build_idea_row,
    detect_post_request,
    next_row,
    project_today,
    rows_for_date,
)

TODAY = date(2026, 12, 10)


def _row(
    date_value: str,
    *,
    plan_id: str = "plan-1",
    status: str = "draft",
    location: str = "TK",
    topic: str = "Тема",
) -> dict:
    return {
        "plan_id": plan_id,
        "location_id": location,
        "date": date_value,
        "topic": topic,
        "status": status,
    }


def test_project_today_uses_project_timezone():
    moment = datetime(2026, 12, 10, 22, 30, tzinfo=timezone.utc)

    assert project_today(now=moment) == date(2026, 12, 11)


def test_empty_and_plan_phrases_mean_today():
    for text in ("", "по плану", "на сегодня"):
        request = detect_post_request(text, today=TODAY)
        assert request.kind == POST_SOURCE_PLAN
        assert request.date == TODAY


def test_tomorrow_and_russian_date_are_parsed():
    assert detect_post_request("на завтра", today=TODAY).date == date(2026, 12, 11)
    assert detect_post_request("на 11 декабря", today=TODAY).date == date(
        2026, 12, 11
    )
    assert detect_post_request("11.12.2026", today=TODAY).date == date(
        2026, 12, 11
    )


def test_past_month_moves_to_next_year():
    request = detect_post_request("на 5 января", today=TODAY)

    assert request.date == date(2027, 1, 5)


def test_yesterday_moves_to_next_year():
    request = detect_post_request("на 10 декабря", today=date(2026, 12, 11))

    assert request.date == date(2027, 12, 10)


def test_next_post_and_pub_id_and_idea():
    assert detect_post_request("следующий пост", today=TODAY).follow_next
    assert (
        detect_post_request("pub-123", today=TODAY).kind
        == POST_SOURCE_UNSUPPORTED
    )
    idea = detect_post_request("пост про креветки", today=TODAY)
    assert idea.kind == POST_SOURCE_IDEA
    assert idea.idea == "пост про креветки"


def test_plan_phrases_with_service_words_mean_plan() -> None:
    for text in (
        "на сегодня по плану",
        "на завтра по плану",
        "пост на сегодня",
        "пост на завтра",
        "сегодня по плану",
        "план на сегодня",
        "сделай пост на сегодня",
    ):
        request = detect_post_request(text, today=TODAY)
        assert request.kind == POST_SOURCE_PLAN, text
    assert detect_post_request("сделай пост на сегодня", today=TODAY).date == TODAY
    assert detect_post_request("на завтра по плану", today=TODAY).date == date(
        2026, 12, 11
    )
    assert detect_post_request("пост на завтра", today=TODAY).date == date(
        2026, 12, 11
    )


def test_tomorrow_phrases_with_polite_words_mean_tomorrow() -> None:
    for text in (
        "сделаем пост на завтра",
        "давай сделаем пост на завтра",
        "хочу пост на завтра",
        "дайте пост на завтра",
        "давай на завтра",
    ):
        request = detect_post_request(text, today=TODAY)
        assert request.kind == POST_SOURCE_PLAN, text
        assert request.date == date(2026, 12, 11), text


def test_plan_phrase_with_date_inside_is_parsed() -> None:
    request = detect_post_request("на 11 декабря по плану", today=TODAY)

    assert request.kind == POST_SOURCE_PLAN
    assert request.date == date(2026, 12, 11)


def test_phrase_with_topic_stays_idea() -> None:
    for text in (
        "на сегодня про креветки",
        "пост про креветки",
        "сделай пост про веники",
    ):
        request = detect_post_request(text, today=TODAY)
        assert request.kind == POST_SOURCE_IDEA, text
        assert request.idea == text


def test_rows_for_date_filters_location_and_date():
    rows = [
        _row("2026-12-11"),
        _row("2026-12-11", plan_id="plan-2", location="ZH_L"),
        _row("2026-12-12", plan_id="plan-3"),
    ]

    found = rows_for_date(rows, "TK", date(2026, 12, 11))

    assert [row["plan_id"] for row in found] == ["plan-1"]


def test_next_row_skips_approved_and_past():
    rows = [
        _row("2026-12-09", plan_id="past-draft"),
        _row("2026-12-11", plan_id="approved", status="approved"),
        _row("2026-12-12", plan_id="later"),
        _row("2026-12-11", plan_id="nearest"),
    ]

    row = next_row(rows, "TK", TODAY)

    assert row is not None
    assert row["plan_id"] == "nearest"
    assert next_row([], "TK", TODAY) is None


def test_idea_row_has_no_plan_id_and_draft_status():
    row = build_idea_row(
        "TK", "Идея поста", date_value=TODAY, format_name="Пост"
    )

    assert row["plan_id"] == ""
    assert row["date"] == "2026-12-10"
    assert row["status"] == "draft"
    assert row["topic"] == "Идея поста"
