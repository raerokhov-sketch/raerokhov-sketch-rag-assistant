"""Прогон CLI-ассистента по списку контрольных вопросов.

Запускает именно `python -m rag_assistant assistant` и передаёт вопросы
в stdin, сохраняя полные ответы.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

QUESTIONS = (
    "Сколько стоит женская стрижка длиной до 25 см?",
    "Сколько стоит детская стрижка до 7 лет?",
    "Сколько стоит пилинг для лица?",
    "Сколько стоит мелирование всей головы у старшего мастера?",
    "Сколько стоит литр безалкогольного пива Старовар?",
    "Что есть из разливных напитков?",
    "Есть ли живые раки?",
    "Какие акции действуют в Лукьяново?",
)


def main() -> None:
    payload = "\n".join([*QUESTIONS, "exit", ""])
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    result = subprocess.run(
        [sys.executable, "-m", "rag_assistant", "assistant"],
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=PROJECT_ROOT,
        env=env,
        timeout=900,
    )
    output = (result.stdout or "") + (result.stderr or "")
    target = PROJECT_ROOT / "storage" / "assistant_answers.txt"
    target.write_text(output, encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
