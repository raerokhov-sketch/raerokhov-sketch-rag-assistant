import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rag_assistant.retrieval import search_documents

QUERIES = [
    "Сколько стоит опарыш?",
    "Какие акции действуют в Лукьяново?",
    "До скольки работает салон и как записаться?",
    "Какие наживки есть для рыбалки?",
]

out = io.StringIO()
for query in QUERIES:
    out.write(f"=== {query}\n")
    for index, chunk in enumerate(search_documents(query), start=1):
        first_line = " / ".join(
            line for line in chunk.text.splitlines() if line.strip()
        )[:150]
        out.write(f"{index}. {first_line}\n")
    out.write("\n")

Path("storage/hybrid_ranking.txt").write_text(out.getvalue(), encoding="utf-8")
print("saved")
