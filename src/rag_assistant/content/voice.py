"""Голосовой ввод: транскрипция голосовых Telegram в текст.

Используется тот же OpenAI-совместимый клиент (ProxyAPI / kosareva.cloud),
модель задаётся ``TRANSCRIBE_MODEL`` в ``.env`` (``whisper-1`` или
``gpt-4o-mini-transcribe``). Сетевые вызовы не выполняются при импорте:
клиент и загрузчик прокидываются через фабрики.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from ..config import TRANSCRIBE_MODEL, TRANSCRIBE_PROMPT

VOICE_FILENAME = "voice.ogg"
VOICE_MIME = "audio/ogg"
DEFAULT_LANGUAGE = "ru"
DEFAULT_PROMPT = TRANSCRIBE_PROMPT
# Известные «галлюцинации» Whisper на тишине и шуме: такой текст нельзя
# маршрутизировать как запрос пользователя.
HALLUCINATION_PHRASES = (
    "редактор субтитров",
    "корректор",
    "продолжение следует",
    "субтитры сделал",
    "спасибо за просмотр",
)
MIN_VOICE_WORDS = 3
MIN_VOICE_DURATION_SECONDS = 1.0
_WORD = re.compile(r"[0-9a-zа-я]+")


class VoiceError(RuntimeError):
    """Ошибка загрузки или распознавания голосового сообщения."""


@dataclass(frozen=True)
class TranscriptionResult:
    """Результат распознавания голосового сообщения."""

    text: str
    model: str
    filename: str


def _response_text(response: object) -> str:
    value = getattr(response, "text", None)
    if value is None and isinstance(response, dict):
        value = response.get("text")
    return " ".join(str(value or "").split())


def voice_duration_seconds(duration: object) -> float | None:
    """Длительность голосового в секундах из поля Telegram ``duration``."""
    if duration is None:
        return None
    try:
        return float(duration)
    except (TypeError, ValueError):
        return None


def looks_like_hallucination(
    text: str, *, duration: object = None, min_words: int = MIN_VOICE_WORDS
) -> bool:
    """True, если распознанный текст — галлюцинация Whisper.

    Условия: голосовое короче секунды, известная служебная фраза субтитров
    или меньше ``min_words`` слов (по умолчанию трёх). Порог снижается, когда
    бот ждёт короткий ответ-локацию («Лукьяново», «для салона»).
    """
    seconds = voice_duration_seconds(duration)
    if seconds is not None and seconds < MIN_VOICE_DURATION_SECONDS:
        return True
    normalized = " ".join(str(text or "").lower().replace("ё", "е").split())
    if any(phrase in normalized for phrase in HALLUCINATION_PHRASES):
        return True
    return len(_WORD.findall(normalized)) < min_words


def transcribe_voice(
    audio: bytes,
    *,
    filename: str = VOICE_FILENAME,
    model: str | None = None,
    client=None,
    language: str = DEFAULT_LANGUAGE,
    prompt: str | None = None,
) -> TranscriptionResult:
    """Распознаёт голосовое сообщение (ogg/opus) в текст."""
    if not audio:
        raise VoiceError("Пустой аудиофайл: распознавать нечего.")
    resolved_model = " ".join(str(model or TRANSCRIBE_MODEL).split())
    if not resolved_model:
        raise VoiceError("Не задана модель распознавания (TRANSCRIBE_MODEL).")
    resolved_prompt = " ".join(
        str(prompt if prompt is not None else TRANSCRIBE_PROMPT).split()
    )
    if client is None:
        from ..config import create_openai_client

        client = create_openai_client()
    request: dict[str, object] = {
        "model": resolved_model,
        "file": (filename, audio, VOICE_MIME),
        "language": language or DEFAULT_LANGUAGE,
    }
    if resolved_prompt:
        request["prompt"] = resolved_prompt
    try:
        response = client.audio.transcriptions.create(**request)
    except Exception as exc:  # noqa: BLE001
        raise VoiceError(f"Распознавание речи недоступно: {exc}") from exc
    text = _response_text(response)
    if not text:
        raise VoiceError("Не удалось распознать речь: пустой текст.")
    return TranscriptionResult(text=text, model=resolved_model, filename=filename)
