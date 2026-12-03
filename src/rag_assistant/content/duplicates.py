"""Антиповторы: сверка новых тем с локальным реестром публикаций."""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from .registry import ContentRegistry, Publication

DUPLICATE_WINDOW_DAYS = 30
TOPIC_SIMILARITY = 0.85
TITLE_SIMILARITY = 0.9
CTA_SIMILARITY = 0.95
HASHTAG_OVERLAP = 0.8
EMPTY_REGISTRY_WARNING = (
    "История публикаций пуста или неполна: повторы не гарантируются."
)
_PUNCTUATION = re.compile(r"[«»\"'`.,:;!?()\[\]{}—–-]+")
_HASHTAG = re.compile(r"#[A-Za-zА-Яа-яЁё0-9_]+")


@dataclass(frozen=True)
class PublicationCandidate:
    """Публикация, которую хотим проверить на повтор."""

    topic: str
    title: str = ""
    cta: str = ""
    hashtags: tuple[str, ...] = ()
    format: str = ""


@dataclass(frozen=True)
class DuplicateMatch:
    """Найденный повтор."""

    publication: Publication
    reason: str
    score: float


def normalize_text(value: str) -> str:
    """Нормализует текст для сравнения."""
    text = str(value or "").lower().replace("ё", "е").replace("\u00a0", " ")
    text = _PUNCTUATION.sub(" ", text)
    return " ".join(text.split())


def hashtag_set(value: str | tuple[str, ...]) -> set[str]:
    """Возвращает набор хештегов в нижнем регистре."""
    items = value if isinstance(value, tuple) else _HASHTAG.findall(str(value))
    return {item.lower().lstrip("#") for item in items if item}


def _similarity(first: str, second: str) -> float:
    left, right = normalize_text(first), normalize_text(second)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    return SequenceMatcher(None, left, right).ratio()


def find_duplicates(
    candidates: list[PublicationCandidate],
    registry: ContentRegistry,
    *,
    days: int = DUPLICATE_WINDOW_DAYS,
) -> list[DuplicateMatch]:
    """Ищет повторы среди публикаций за последние ``days`` дней."""
    history = registry.publications_since(days=days)
    matches: list[DuplicateMatch] = []
    for candidate in candidates:
        candidate_tags = hashtag_set(candidate.hashtags)
        for publication in history:
            topic_score = _similarity(candidate.topic, publication.topic)
            publication_topic = normalize_text(publication.topic)
            candidate_topic = normalize_text(candidate.topic)
            if (
                publication_topic
                and len(publication_topic) >= 5
                and publication_topic in candidate_topic
            ):
                topic_score = max(topic_score, 0.95)
            if topic_score >= TOPIC_SIMILARITY:
                matches.append(
                    DuplicateMatch(
                        publication=publication,
                        reason=(
                            "та же тема за последние "
                            f"{days} дней: «{publication.topic}»"
                        ),
                        score=topic_score,
                    )
                )
                continue

            title_score = _similarity(candidate.title, publication.title)
            if candidate.title and title_score >= TITLE_SIMILARITY:
                matches.append(
                    DuplicateMatch(
                        publication=publication,
                        reason=f"почти идентичный заголовок: «{publication.title}»",
                        score=title_score,
                    )
                )
                continue

            cta_score = _similarity(candidate.cta, publication.cta)
            if candidate.cta and cta_score >= CTA_SIMILARITY:
                matches.append(
                    DuplicateMatch(
                        publication=publication,
                        reason=f"тот же CTA без изменения: «{publication.cta}»",
                        score=cta_score,
                    )
                )
                continue

            history_tags = hashtag_set(publication.hashtags)
            if candidate_tags and history_tags:
                overlap = len(candidate_tags & history_tags) / len(
                    candidate_tags | history_tags
                )
                if overlap >= HASHTAG_OVERLAP:
                    matches.append(
                        DuplicateMatch(
                            publication=publication,
                            reason="тот же набор хештегов",
                            score=overlap,
                        )
                    )
    return matches


def recent_topics(registry: ContentRegistry, days: int = 30, limit: int = 15) -> list[str]:
    """Темы публикаций за период — для передачи модели как запрет на повтор."""
    topics: list[str] = []
    for publication in registry.publications_since(days=days):
        topic = publication.topic.strip()
        if topic and topic not in topics:
            topics.append(topic)
        if len(topics) >= limit:
            break
    return topics
