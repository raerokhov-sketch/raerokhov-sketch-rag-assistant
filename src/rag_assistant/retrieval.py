"""Семантический поиск по документам в ChromaDB с гибридным ранжированием."""

import re
from dataclasses import dataclass

from .vector_store import embed_texts, get_collection

MIN_TOP_K = 5
MIN_CANDIDATES = 30
CANDIDATE_MULTIPLIER = 3
KEYWORD_WEIGHT = 2.0
KEYWORD_ONLY_DISTANCE = 1.0
STOP_WORDS = frozenset(
    {
        "сколько",
        "какие",
        "что",
        "есть",
        "для",
        "и",
        "в",
        "на",
        "где",
        "как",
        "до",
        "по",
        "у",
        "с",
    }
)
_WORD_PATTERN = re.compile(r"[0-9a-zа-яё]+")
LOCATION_SYNONYMS = {
    "лукьяново": ("zh_l",),
    "скрипово": ("zh_s",),
    "беляево": ("tk_bl",),
    "бабушкинская": ("tk_bb",),
    "менжинского": ("tk_bb",),
}
WORD_SYNONYMS = {
    "работает": ("часы", "график", "время"),
    "работа": ("часы", "график"),
}


@dataclass(frozen=True)
class RetrievedChunk:
    text: str
    source: str
    distance: float


def normalize_words(text: str) -> list[str]:
    """Приводит текст к списку значимых слов (нижний регистр, без пунктуации)."""
    lowered = text.lower().replace("ё", "е")
    return [
        word
        for word in _WORD_PATTERN.findall(lowered)
        if len(word) >= 2 and word not in STOP_WORDS
    ]


def keyword_score(query_words: list[str], text: str) -> int:
    """Считает, сколько значимых слов запроса встречается в тексте чанка.

    Сравнение идёт по основе слова (первые 5 символов), чтобы «акции» находило
    «Акция», а «записаться» — «запись». Для названий точек дополнительно
    проверяются идентификаторы локаций (Лукьяново → ZH_L, Беляево → TK_BL).
    """
    if not query_words:
        return 0
    text_stems = {word[:5] for word in normalize_words(text)}
    lowered_text = text.lower().replace("ё", "е")
    score = 0
    for word in query_words:
        if word[:5] in text_stems:
            score += 1
            continue
        if any(
            synonym[:5] in text_stems
            for synonym in WORD_SYNONYMS.get(word, ())
        ):
            score += 1
            continue
        synonyms = LOCATION_SYNONYMS.get(word, ())
        if any(synonym in lowered_text for synonym in synonyms):
            score += 1
    return score


def vector_score(distance: float) -> float:
    """Преобразует distance в score от 0 до 1: ближе — больше."""
    return 1.0 / (1.0 + max(distance, 0.0))


def search_documents(query: str, top_k: int = MIN_TOP_K) -> list[RetrievedChunk]:
    """Возвращает ``top_k`` лучших чанков с гибридным ранжированием.

    Кандидаты из ChromaDB берутся с запасом, к ним добавляются чанки с
    совпадением по ключевым словам (даже если векторный поиск их не поднял),
    затем всё пересортировывается:
    ``final_score = keyword_score * 2 + 1 / (1 + distance)``.
    """
    if not query.strip():
        raise ValueError("Поисковый запрос не должен быть пустым.")
    if top_k < 1:
        raise ValueError("top_k должен быть положительным.")
    top_k = max(top_k, MIN_TOP_K)

    collection = get_collection()
    if collection.count() == 0:
        return []

    query_words = normalize_words(query)
    query_embedding = embed_texts([query])[0]
    candidates_count = max(MIN_CANDIDATES, top_k * CANDIDATE_MULTIPLIER)
    results = collection.query(
        query_embeddings=[query_embedding],
        n_results=candidates_count,
        include=["documents", "metadatas", "distances"],
    )

    documents = results["documents"][0]
    metadatas = results["metadatas"][0]
    distances = results["distances"][0]

    candidates: dict[tuple[str, str], tuple[float, RetrievedChunk]] = {}
    for document, metadata, distance in zip(documents, metadatas, distances):
        if document is None or metadata is None or distance is None:
            continue
        chunk = RetrievedChunk(
            text=str(document),
            source=str(metadata["source"]),
            distance=float(distance),
        )
        candidates[(chunk.source, chunk.text)] = (chunk.distance, chunk)

    # Добираем чанки, которые не попали в векторную выборку, но содержат слова
    # запроса: короткие запросы иначе теряются среди длинных чанков.
    if query_words:
        stored = collection.get(include=["documents", "metadatas"])
        for document, metadata in zip(
            stored.get("documents") or [], stored.get("metadatas") or []
        ):
            if document is None or metadata is None:
                continue
            key = (str(metadata["source"]), str(document))
            if key in candidates:
                continue
            if keyword_score(query_words, str(document)):
                candidates[key] = (
                    KEYWORD_ONLY_DISTANCE,
                    RetrievedChunk(
                        text=str(document),
                        source=str(metadata["source"]),
                        distance=KEYWORD_ONLY_DISTANCE,
                    ),
                )

    scored: list[tuple[float, RetrievedChunk]] = []
    for distance, chunk in candidates.values():
        keywords = keyword_score(query_words, chunk.text)
        final_score = keywords * KEYWORD_WEIGHT + vector_score(distance)
        scored.append((final_score, chunk))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [chunk for _score, chunk in scored[:top_k]]

