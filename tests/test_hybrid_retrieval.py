import unittest
from unittest.mock import patch

from rag_assistant.retrieval import (
    MIN_CANDIDATES,
    MIN_TOP_K,
    keyword_score,
    normalize_words,
    search_documents,
    vector_score,
)

DOCUMENTS = [
    "#Хештег #РазливноеПиво",
    "Лист: 04_Банк хештегов #АкцииЗаокскийРайон",
    "Лист: 10_Товары Жидкого Хлеба\nНаименование: Опарыш белый\nРозничная цена: 45",
    "Лист: 07_Акции и новости\nlocation_id: ZH_L\nНазвание: Акция в Лукьяново\n"
    "Условия: Скидка 10%",
    "Лист: 01_Профиль бизнеса\nlocation_id: TK\nНазвание: Точка Красоты\n"
    "Часы: 10:00–22:00\nОнлайн-запись: https://n1411846.yclients.ru",
    "Текст брифа про салон и работу мастеров",
]
DISTANCES = [0.70, 0.69, 0.75, 0.76, 0.80, 0.45]


class _FakeCollection:
    def __init__(
        self,
        documents,
        distances,
        empty: bool = False,
        query_limit: int | None = None,
    ) -> None:
        self._documents = documents
        self._distances = distances
        self._empty = empty
        self._query_limit = query_limit
        self.last_n_results: int | None = None

    def count(self) -> int:
        return 0 if self._empty else len(self._documents)

    def query(self, *, query_embeddings, n_results, include):
        self.last_n_results = n_results
        limit = min(n_results, len(self._documents))
        if self._query_limit is not None:
            limit = min(limit, self._query_limit)
        return {
            "documents": [self._documents[:limit]],
            "metadatas": [
                [{"source": "test.txt"} for _ in range(limit)]
            ],
            "distances": [self._distances[:limit]],
        }

    def get(self, include=None):
        return {
            "documents": list(self._documents),
            "metadatas": [{"source": "test.txt"} for _ in self._documents],
        }


class HybridSearchTests(unittest.TestCase):
    def _search(self, query: str, top_k: int = MIN_TOP_K):
        collection = _FakeCollection(DOCUMENTS, DISTANCES)
        with (
            patch(
                "rag_assistant.retrieval.get_collection",
                return_value=collection,
            ),
            patch(
                "rag_assistant.retrieval.embed_texts",
                return_value=[[0.1, 0.2]],
            ),
        ):
            hits = search_documents(query, top_k=top_k)
        return hits, collection

    def test_bait_question_raises_bait_chunk(self) -> None:
        hits, _ = self._search("Сколько стоит опарыш?")

        top_texts = [hit.text for hit in hits[:3]]
        self.assertTrue(any("Опарыш белый" in text for text in top_texts))

    def test_promo_question_raises_promo_chunk(self) -> None:
        hits, _ = self._search("Какие акции действуют в Лукьяново?")

        top_texts = [hit.text for hit in hits[:3]]
        self.assertTrue(any("Акция в Лукьяново" in text for text in top_texts))

    def test_schedule_question_raises_profile_chunk(self) -> None:
        hits, _ = self._search("До скольки работает салон и как записаться?")

        top_texts = [hit.text for hit in hits[:3]]
        self.assertTrue(any("10:00–22:00" in text for text in top_texts))

    def test_requests_candidates_above_top_k(self) -> None:
        _hits, collection = self._search("Сколько стоит опарыш?", top_k=5)

        self.assertEqual(collection.last_n_results, max(MIN_CANDIDATES, 5 * 3))

    def test_empty_collection_returns_empty_list(self) -> None:
        collection = _FakeCollection([], [], empty=True)
        with (
            patch(
                "rag_assistant.retrieval.get_collection",
                return_value=collection,
            ),
            patch(
                "rag_assistant.retrieval.embed_texts",
                return_value=[[0.1]],
            ),
        ):
            self.assertEqual(search_documents("опарыш"), [])

    def test_rejects_empty_query(self) -> None:
        with self.assertRaises(ValueError):
            search_documents("   ")

    def test_returns_at_least_five_results(self) -> None:
        hits, _ = self._search("опарыш", top_k=1)

        self.assertEqual(len(hits), MIN_TOP_K)

    def test_keyword_candidate_outside_vector_selection_is_added(self) -> None:
        collection = _FakeCollection(DOCUMENTS, DISTANCES, query_limit=2)
        with (
            patch(
                "rag_assistant.retrieval.get_collection",
                return_value=collection,
            ),
            patch(
                "rag_assistant.retrieval.embed_texts",
                return_value=[[0.1, 0.2]],
            ),
        ):
            hits = search_documents("Сколько стоит опарыш?")

        self.assertTrue(
            any("Опарыш белый" in hit.text for hit in hits[:3])
        )


class KeywordScoreTests(unittest.TestCase):
    def test_stop_words_are_ignored(self) -> None:
        self.assertEqual(
            normalize_words("Сколько стоит опарыш?"), ["стоит", "опарыш"]
        )

    def test_score_matches_word_stems(self) -> None:
        self.assertEqual(
            keyword_score(["акции", "лукьяново"], "Лист: 07_Акции и новости, Акция в Лукьяново"),
            2,
        )

    def test_vector_score_is_between_zero_and_one(self) -> None:
        self.assertEqual(vector_score(0.0), 1.0)
        self.assertLess(vector_score(1.0), 1.0)
        self.assertGreater(vector_score(0.5), vector_score(1.0))


if __name__ == "__main__":
    unittest.main()
