import unittest
from unittest.mock import patch

from chromadb.errors import InternalError

from rag_assistant.ingestion import UPSERT_BATCH_SIZE, _upsert_in_batches


class _Collection:
    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.attempts = 0
        self.calls: list[dict] = []

    def upsert(self, **kwargs) -> None:
        self.attempts += 1
        if self.attempts <= self.failures:
            raise InternalError("Error loading hnsw index")
        self.calls.append(kwargs)


def _payload(count: int):
    return (
        [f"id-{index}" for index in range(count)],
        [f"doc-{index}" for index in range(count)],
        [
            {"source": "guide.txt", "chunk_index": index, "content_hash": "hash"}
            for index in range(count)
        ],
        [[0.1, 0.2] for _ in range(count)],
    )


class UpsertBatchTests(unittest.TestCase):
    def test_writes_in_batches_of_fifty(self) -> None:
        collection = _Collection()

        with patch("rag_assistant.ingestion.time.sleep") as sleep:
            _upsert_in_batches(collection, *_payload(120))

        self.assertEqual(UPSERT_BATCH_SIZE, 50)
        self.assertEqual([len(call["ids"]) for call in collection.calls], [50, 50, 20])
        self.assertEqual(sleep.call_count, 3)
        sleep.assert_called_with(0.2)

    def test_retries_transient_error(self) -> None:
        collection = _Collection(failures=2)

        with patch("rag_assistant.ingestion.time.sleep") as sleep:
            _upsert_in_batches(collection, *_payload(60))

        self.assertEqual(len(collection.calls), 2)
        delays = [call.args[0] for call in sleep.call_args_list]
        self.assertIn(1.0, delays)
        self.assertIn(2.0, delays)

    def test_stops_after_three_retries(self) -> None:
        collection = _Collection(failures=10)

        with patch("rag_assistant.ingestion.time.sleep") as sleep:
            with self.assertRaises(RuntimeError) as context:
                _upsert_in_batches(collection, *_payload(60))

        message = str(context.exception)
        self.assertIn("батч 1", message)
        self.assertIn("чанки 1–50", message)
        self.assertIn("До сбоя записано чанков: 0", message)
        self.assertEqual(collection.attempts, 4)
        delays = [call.args[0] for call in sleep.call_args_list]
        self.assertEqual(delays, [1.0, 2.0, 4.0])


if __name__ == "__main__":
    unittest.main()
