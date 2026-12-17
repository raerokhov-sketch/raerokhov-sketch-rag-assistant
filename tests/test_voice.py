"""Голосовой ввод: загрузка, транскрипция и маршрутизация (без сети в тестах)."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import requests
from quality_fixtures import facts_tk

from rag_assistant.bot.client import TelegramClient, TelegramError
from rag_assistant.bot.handlers import (
    VOICE_DOWNLOAD_ERROR_TEXT,
    VOICE_EMPTY_TEXT,
    VOICE_RECOGNIZED_PREFIX,
    TelegramBot,
)
from rag_assistant.content.voice import (
    VOICE_FILENAME,
    VoiceError,
    transcribe_voice,
)

CHAT_ID = 100
USER_ID = 1
AUDIO_BYTES = b"OggS" + b"fake-opus-voice"


def _voice_update(file_id: str = "voice-file-1") -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "voice": {"file_id": file_id, "duration": 4},
        }
    }


def _text_update(text: str) -> dict:
    return {
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": USER_ID},
            "text": text,
        }
    }


def _callback(data: str) -> dict:
    return {
        "callback_query": {
            "id": "callback-1",
            "from": {"id": USER_ID},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        }
    }


class FakeFetcher:
    def __init__(self, *, audio: bytes = AUDIO_BYTES, error: Exception | None = None):
        self.audio = audio
        self.error = error
        self.calls: list[str] = []

    def fetch_voice(self, file_id: str):
        self.calls.append(file_id)
        if self.error is not None:
            raise self.error
        return "voice/file_1.oga", self.audio


class FakeTranscriptionClient:
    def __init__(self, *, text: str = "на завтра", error: Exception | None = None):
        self.text = text
        self.error = error
        self.calls: list[dict] = []
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(text=self.text)


class VoiceTranscriptionTests(unittest.TestCase):
    def test_transcribes_voice_through_injected_client(self) -> None:
        client = FakeTranscriptionClient(text="  свободные   окна на сегодня ")

        result = transcribe_voice(AUDIO_BYTES, client=client, model="whisper-1")

        self.assertEqual(result.text, "свободные окна на сегодня")
        self.assertEqual(result.model, "whisper-1")
        self.assertEqual(result.filename, VOICE_FILENAME)
        call = client.calls[0]
        self.assertEqual(call["model"], "whisper-1")
        self.assertEqual(call["language"], "ru")
        self.assertEqual(call["file"][0], VOICE_FILENAME)
        self.assertEqual(call["file"][1], AUDIO_BYTES)

    def test_empty_audio_is_rejected(self) -> None:
        with self.assertRaises(VoiceError):
            transcribe_voice(b"", client=FakeTranscriptionClient())

    def test_api_error_becomes_voice_error(self) -> None:
        client = FakeTranscriptionClient(error=RuntimeError("no balance"))
        with self.assertRaises(VoiceError):
            transcribe_voice(AUDIO_BYTES, client=client, model="whisper-1")

    def test_empty_text_becomes_voice_error(self) -> None:
        client = FakeTranscriptionClient(text="   ")
        with self.assertRaises(VoiceError):
            transcribe_voice(AUDIO_BYTES, client=client, model="whisper-1")

    def test_alternative_transcribe_model_is_passed(self) -> None:
        client = FakeTranscriptionClient(text="проверка")

        transcribe_voice(AUDIO_BYTES, client=client, model="gpt-4o-mini-transcribe")

        self.assertEqual(client.calls[0]["model"], "gpt-4o-mini-transcribe")


class TelegramVoiceClientTests(unittest.TestCase):
    @staticmethod
    def _json_response(payload: dict) -> Mock:
        response = Mock()
        response.status_code = 200
        response.json.return_value = payload
        response.text = "{}"
        return response

    @staticmethod
    def _file_response(content: bytes = AUDIO_BYTES) -> Mock:
        response = Mock()
        response.status_code = 200
        response.content = content
        return response

    def test_fetch_voice_downloads_file(self) -> None:
        session = Mock()
        session.get.side_effect = [
            self._json_response(
                {
                    "ok": True,
                    "result": {
                        "file_path": "voice/file_1.oga",
                        "file_size": len(AUDIO_BYTES),
                    },
                }
            ),
            self._file_response(),
        ]
        client = TelegramClient("token", session=session)

        file_path, content = client.fetch_voice("voice-file-1")

        self.assertEqual(file_path, "voice/file_1.oga")
        self.assertEqual(content, AUDIO_BYTES)
        get_file_url = session.get.call_args_list[0].args[0]
        download_url = session.get.call_args_list[1].args[0]
        self.assertTrue(get_file_url.endswith("/getFile"))
        self.assertTrue(
            download_url.endswith("/file/bottoken/voice/file_1.oga")
        )

    def test_voice_over_20_mb_rejected_by_declared_size(self) -> None:
        session = Mock()
        session.get.return_value = self._json_response(
            {
                "ok": True,
                "result": {
                    "file_path": "voice/big.oga",
                    "file_size": 25 * 1024 * 1024,
                },
            }
        )
        client = TelegramClient("token", session=session)

        with self.assertRaises(TelegramError):
            client.fetch_voice("big-file")
        self.assertEqual(session.get.call_count, 1)

    def test_download_file_respects_limit(self) -> None:
        session = Mock()
        session.get.return_value = self._file_response(b"x" * 100)
        client = TelegramClient("token", session=session)

        with self.assertRaises(TelegramError):
            client.download_file("voice/file.oga", max_bytes=10)

    def test_download_file_network_error_becomes_telegram_error(self) -> None:
        session = Mock()
        session.get.side_effect = requests.ConnectionError("no route")
        client = TelegramClient("token", session=session)

        with self.assertRaises(TelegramError):
            client.download_file("voice/file.oga")


class RecordingTranscriber:
    """Фейковая транскрипция для бота: без сети."""

    def __init__(self, *, text: str = "", error: Exception | None = None):
        self.text = text
        self.error = error
        self.calls: list[tuple[bytes, str]] = []

    def __call__(self, audio, filename="voice.ogg"):
        self.calls.append((audio, filename))
        if self.error is not None:
            raise self.error
        return self.text


class FakeAssistant:
    def __init__(self) -> None:
        self.quick_calls: list[tuple] = []

    def quick(self, location_id, request):
        from rag_assistant.content.assistant import Reply

        self.quick_calls.append((location_id, request))
        return Reply(
            mode="quick",
            location_id=location_id,
            text="Ответ ассистента",
            status="Готов к проверке",
        )


class BotVoiceTests(unittest.TestCase):
    def _bot(self, fetcher=None, transcriber=None, allowed=(USER_ID,)):
        assistant = FakeAssistant()
        bot = TelegramBot(
            assistant=assistant,
            voice_fetcher_factory=(lambda: fetcher) if fetcher is not None else None,
            voice_transcriber_factory=(
                (lambda: transcriber) if transcriber is not None else None
            ),
            allowed_user_ids=allowed,
        )
        return bot, assistant

    @staticmethod
    def _open_quick(bot: TelegramBot) -> None:
        bot.handle(_callback("mode:quick"))
        bot.handle(_callback("loc:TK"))

    def test_voice_is_recognised_and_routed_like_text(self) -> None:
        fetcher = FakeFetcher()
        transcriber = RecordingTranscriber(text="что нового в салоне")
        bot, assistant = self._bot(fetcher=fetcher, transcriber=transcriber)
        self._open_quick(bot)

        messages = bot.handle(_voice_update("voice-file-1"))

        self.assertEqual(
            messages[0].text, f"{VOICE_RECOGNIZED_PREFIX}что нового в салоне"
        )
        self.assertIn("Ответ ассистента", messages[1].text)
        self.assertEqual(assistant.quick_calls, [("TK", "что нового в салоне")])
        self.assertEqual(fetcher.calls, ["voice-file-1"])
        self.assertEqual(transcriber.calls[0][0], AUDIO_BYTES)

    def test_audio_message_is_handled_too(self) -> None:
        bot, _assistant = self._bot(
            fetcher=FakeFetcher(),
            transcriber=lambda audio, filename="": "привет",
        )
        self._open_quick(bot)
        update = {
            "message": {
                "chat": {"id": CHAT_ID},
                "from": {"id": USER_ID},
                "audio": {"file_id": "audio-1"},
            }
        }

        messages = bot.handle(update)

        self.assertEqual(messages[0].text, f"{VOICE_RECOGNIZED_PREFIX}привет")

    def test_voice_command_resets_dialog(self) -> None:
        bot, _assistant = self._bot(
            fetcher=FakeFetcher(),
            transcriber=lambda audio, filename="": "/start",
        )

        messages = bot.handle(_voice_update())

        self.assertEqual(messages[0].text, f"{VOICE_RECOGNIZED_PREFIX}/start")
        self.assertIn("Контент-ассистент", messages[1].text)

    def test_download_error_is_reported(self) -> None:
        fetcher = FakeFetcher(error=TelegramError("нет сети"))
        bot, _assistant = self._bot(
            fetcher=fetcher, transcriber=lambda audio, filename="": "текст"
        )

        messages = bot.handle(_voice_update())

        self.assertEqual(
            messages[0].text,
            VOICE_DOWNLOAD_ERROR_TEXT.format(error="нет сети"),
        )

    def test_transcription_error_is_reported(self) -> None:
        def failing(audio, filename=""):
            raise VoiceError("сервис недоступен")

        bot, _assistant = self._bot(fetcher=FakeFetcher(), transcriber=failing)

        messages = bot.handle(_voice_update())

        self.assertIn("Не удалось распознать голосовое сообщение", messages[0].text)

    def test_empty_transcription_asks_to_repeat(self) -> None:
        bot, _assistant = self._bot(
            fetcher=FakeFetcher(),
            transcriber=RecordingTranscriber(text="   "),
        )

        messages = bot.handle(_voice_update())

        self.assertEqual(messages[0].text, VOICE_EMPTY_TEXT)

    def test_missing_fetcher_factory_is_reported(self) -> None:
        bot, _assistant = self._bot(
            fetcher=None, transcriber=lambda audio, filename="": "текст"
        )

        messages = bot.handle(_voice_update())

        self.assertIn("Не удалось загрузить голосовое сообщение", messages[0].text)

    def test_voice_denied_for_foreign_user(self) -> None:
        fetcher = FakeFetcher()
        bot, _assistant = self._bot(fetcher=fetcher, allowed=(999,))

        messages = bot.handle(_voice_update())

        self.assertIn("Доступ ограничен", messages[0].text)
        self.assertEqual(fetcher.calls, [])


if __name__ == "__main__":
    unittest.main()
