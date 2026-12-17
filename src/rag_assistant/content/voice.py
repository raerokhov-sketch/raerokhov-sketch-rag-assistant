"""Голосовой ввод: транскрипция голосовых Telegram в текст.

Используется тот же OpenAI-совместимый клиент (ProxyAPI / kosareva.cloud),
модель задаётся ``TRANSCRIBE_MODEL`` в ``.env`` (``whisper-1`` или
``gpt-4o-mini-transcribe``). Сетевые вызовы не выполняются при импорте:
клиент и загрузчик прокидываются через фабрики.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..config import TRANSCRIBE_MODEL

VOICE_FILENAME = "voice.ogg"
VOICE_MIME = "audio/ogg"
DEFAULT_LANGUAGE = "ru"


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


def transcribe_voice(
    audio: bytes,
    *,
    filename: str = VOICE_FILENAME,
    model: str | None = None,
    client=None,
    language: str = DEFAULT_LANGUAGE,
) -> TranscriptionResult:
    """Распознаёт голосовое сообщение (ogg/opus) в текст."""
    if not audio:
        raise VoiceError("Пустой аудиофайл: распознавать нечего.")
    resolved_model = " ".join(str(model or TRANSCRIBE_MODEL).split())
    if not resolved_model:
        raise VoiceError("Не задана модель распознавания (TRANSCRIBE_MODEL).")
    if client is None:
        from ..config import create_openai_client

        client = create_openai_client()
    try:
        response = client.audio.transcriptions.create(
            model=resolved_model,
            file=(filename, audio, VOICE_MIME),
            language=language,
        )
    except Exception as exc:  # noqa: BLE001
        raise VoiceError(f"Распознавание речи недоступно: {exc}") from exc
    text = _response_text(response)
    if not text:
        raise VoiceError("Не удалось распознать речь: пустой текст.")
    return TranscriptionResult(text=text, model=resolved_model, filename=filename)
