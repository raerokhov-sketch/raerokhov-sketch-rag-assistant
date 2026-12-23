"""Поиск по базе знаний с фильтрами по метаданным."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ..config import KNOWLEDGE_COLLECTION
from ..vector_store import embed_texts, get_collection
from .locations import expand_location_filter, hashtag_allowed_for

MetadataValue = str | int | float | bool


@dataclass(frozen=True)
class KnowledgeHit:
    """Найденный фрагмент базы знаний."""

    text: str
    distance: float
    metadata: dict[str, MetadataValue]

    @property
    def location_id(self) -> str:
        return str(self.metadata.get("location_id", ""))

    @property
    def sheet_key(self) -> str:
        return str(self.metadata.get("sheet_key", ""))

    @property
    def entity_name(self) -> str:
        return str(self.metadata.get("entity_name", ""))

    @property
    def chunk_kind(self) -> str:
        return str(self.metadata.get("chunk_kind", ""))


def build_where(**filters: object) -> dict | None:
    """Собирает фильтр ChromaDB из именованных аргументов.

    Для ``location_id`` автоматически добавляется общий ассортимент
    «Жидкого хлеба»: ``ZH_L`` и ``ZH_S`` видят ``ZH_SHARED``.
    """
    clauses: list[dict] = []
    for key, value in filters.items():
        if value is None or value == "" or value == []:
            continue
        if key == "location_id":
            raw_values = (
                list(value)
                if isinstance(value, (list, tuple, set, frozenset))
                else [value]
            )
            expanded: list[str] = []
            for item in raw_values:
                for code in expand_location_filter(str(item)) or []:
                    if code not in expanded:
                        expanded.append(code)
            if not expanded:
                continue
            if len(expanded) == 1:
                clauses.append({"location_id": expanded[0]})
            else:
                clauses.append({"location_id": {"$in": expanded}})
        elif isinstance(value, (list, tuple, set, frozenset)):
            values = [item for item in value if item not in (None, "")]
            if values:
                clauses.append({key: {"$in": list(values)}})
        elif isinstance(value, bool):
            clauses.append({key: value})
        else:
            clauses.append({key: str(value)})

    if not clauses:
        return None
    if len(clauses) == 1:
        return clauses[0]
    return {"$and": clauses}


def search_knowledge(
    query: str,
    *,
    top_k: int = 6,
    collection=None,
    **filters: object,
) -> list[KnowledgeHit]:
    """Ищет фрагменты базы знаний по смыслу с фильтрами по метаданным."""
    if not query.strip():
        raise ValueError("Поисковый запрос не должен быть пустым.")
    if top_k < 1:
        raise ValueError("top_k должен быть положительным.")

    store = collection if collection is not None else get_collection(KNOWLEDGE_COLLECTION)
    if store.count() == 0:
        return []

    where = build_where(**filters)
    query_embedding = embed_texts([query])[0]
    results = store.query(
        query_embeddings=[query_embedding],
        n_results=top_k,
        where=where,
        include=["documents", "metadatas", "distances"],
    )
    documents = (results.get("documents") or [[]])[0]
    metadatas = (results.get("metadatas") or [[]])[0]
    distances = (results.get("distances") or [[]])[0]
    return [
        KnowledgeHit(text=str(document), distance=float(distance), metadata=dict(metadata))
        for document, metadata, distance in zip(documents, metadatas, distances)
        if document is not None and metadata is not None and distance is not None
    ]


def search_hashtags(
    query: str,
    *,
    location_id: str | None = None,
    platform: str | None = None,
    niche: str | None = None,
    hashtag_type: str | None = None,
    top_k: int = 10,
    collection=None,
) -> list[KnowledgeHit]:
    """Ищет хештеги, отбрасывая чужие гео-теги.

    Гео-хештеги Лукьяново и Скрипово не смешиваются: тег другой локации
    не попадает в выдачу.
    """
    hits = search_knowledge(
        query,
        top_k=max(top_k * 4, top_k),
        collection=collection,
        sheet_key="hashtags",
        platform=platform,
        niche=niche,
        hashtag_type=hashtag_type,
        chunk_kind="row",
    )
    allowed: list[KnowledgeHit] = []
    for hit in hits:
        if not location_id:
            allowed.append(hit)
        elif hashtag_allowed_for(str(hit.metadata.get("geo_hint", "")), location_id):
            allowed.append(hit)
        if len(allowed) >= top_k:
            break
    return allowed


def find_by_metadata(
    *,
    top_k: int = 20,
    collection=None,
    **filters: object,
) -> list[KnowledgeHit]:
    """Возвращает записи по точным фильтрам без семантического поиска.

    Нужен для детерминированных выборок: активные услуги, акции локации,
    профиль локации, CTA и хештеги конкретной площадки.
    """
    store = collection if collection is not None else get_collection(KNOWLEDGE_COLLECTION)
    where = build_where(**filters)
    if where is None:
        raise ValueError("Нужен хотя бы один фильтр.")
    results = store.get(where=where, limit=top_k, include=["documents", "metadatas"])
    documents: Sequence[str] = results.get("documents") or []
    metadatas = results.get("metadatas") or []
    return [
        KnowledgeHit(text=str(document), distance=0.0, metadata=dict(metadata))
        for document, metadata in zip(documents, metadatas)
        if document is not None and metadata is not None
    ]
