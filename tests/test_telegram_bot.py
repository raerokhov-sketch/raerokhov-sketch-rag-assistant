import unittest
from unittest.mock import Mock

from rag_assistant.bot.client import TelegramClient, TelegramError, split_message
from rag_assistant.bot.handlers import (
    ACCESS_DENIED_TEXT,
    STATUS_FIX,
    STATUS_PREFIX,
    STATUS_READY,
    TelegramBot,
    format_reply,
)
from rag_assistant.bot.session import MODE_TITLES, MODES
from rag_assistant.content.assistant import Reply
from rag_assistant.knowledge.locations import LOCATION_TK

CHAT_ID = 100
USER_ID = 1


def message_update(text: str, user_id: int = USER_ID) -> dict:
    return {
        "update_id": 1,
        "message": {
            "chat": {"id": CHAT_ID},
            "from": {"id": user_id},
            "text": text,
        },
    }


def callback_update(data: str, user_id: int = USER_ID) -> dict:
    return {
        "update_id": 2,
        "callback_query": {
            "id": "callback-1",
            "from": {"id": user_id},
            "message": {"chat": {"id": CHAT_ID}},
            "data": data,
        },
    }


class FakeAssistant:
    """Подменяет контент-ассистента, чтобы тесты были офлайн."""

    def __init__(self, text: str = "Ответ ассистента") -> None:
        self.text = text
        self.calls: list[tuple] = []

    def _reply(self, mode: str, location_id: str) -> Reply:
        return Reply(
            mode=mode,
            location_id=location_id,
            text=self.text,
            status=STATUS_READY,
        )

    def plan(
        self,
        location_id,
        start=None,
        days=7,
        *,
        previous_topics=(),
        regen_nonce=0,
        extra_instruction="",
    ):
        self.calls.append(("plan", location_id, days))
        return self._reply("plan", location_id)

    def ideas(self, location_id, source_plan=None, goal=None):
        self.calls.append(("ideas", location_id, source_plan))
        return self._reply("ideas", location_id)

    def quick(self, location_id, request):
        self.calls.append(("quick", location_id, request))
        return self._reply("quick", location_id)

    def draft(self, location_id, idea, count=3):
        self.calls.append(("draft", location_id, idea, count))
        return self._reply("draft", location_id)

    def check(self, location_id, text):
        self.calls.append(("check", location_id, text))
        return self._reply("check", location_id)

    def post(self, location_id, text, visual_description=""):
        self.calls.append(("post", location_id, text))
        return self._reply("post", location_id)


class MenuTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assistant = FakeAssistant()
        self.bot = TelegramBot(self.assistant)

    def test_start_shows_all_six_modes(self) -> None:
        messages = self.bot.handle(message_update("/start"))

        self.assertEqual(len(messages), 1)
        buttons = [
            button["text"]
            for row in messages[0].reply_markup["inline_keyboard"]
            for button in row
        ]
        self.assertEqual(len(buttons), 6)
        for title in MODE_TITLES.values():
            self.assertIn(title, messages[0].text)

    def test_unknown_text_asks_for_mode(self) -> None:
        messages = self.bot.handle(message_update("привет"))

        self.assertIn("выберите режим", messages[0].text.lower())

    def test_empty_text_is_rejected(self) -> None:
        messages = self.bot.handle(
            {"update_id": 3, "message": {"chat": {"id": CHAT_ID}, "from": {"id": USER_ID}}}
        )

        self.assertIn("только текстовые", messages[0].text)

    def test_access_denied_for_unknown_user(self) -> None:
        bot = TelegramBot(self.assistant, allowed_user_ids=[USER_ID])

        messages = bot.handle(message_update("/start", user_id=999))

        self.assertEqual(messages[0].text, ACCESS_DENIED_TEXT)
        self.assertEqual(self.assistant.calls, [])


class FlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assistant = FakeAssistant()
        self.bot = TelegramBot(self.assistant)

    def _choose_mode(self, mode: str) -> None:
        self.bot.handle(callback_update(f"mode:{mode}"))
        self.bot.handle(callback_update("loc:TK"))

    def test_quick_flow_returns_status(self) -> None:
        self.bot.handle(callback_update("mode:quick"))

        location_prompt = self.bot.handle(callback_update("loc:TK"))
        self.assertIn("Опишите бизнес-задачу", location_prompt[0].text)

        messages = self.bot.handle(message_update("Нужны идеи про уход за волосами"))

        self.assertEqual(self.assistant.calls, [("quick", LOCATION_TK, "Нужны идеи про уход за волосами")])
        self.assertIn(f"{STATUS_PREFIX} {STATUS_READY}", messages[0].text)
        self.assertIn("Режим: Быстрый запрос", messages[0].text)
        self.assertIn("Точка Красоты", messages[0].text)

    def test_plan_flow_uses_selected_period(self) -> None:
        self.bot.handle(callback_update("mode:plan"))
        self.bot.handle(callback_update("loc:TK"))

        messages = self.bot.handle(callback_update("period:7"))

        self.assertEqual(self.assistant.calls, [("plan", LOCATION_TK, 7)])
        self.assertIn(f"{STATUS_PREFIX} {STATUS_READY}", messages[0].text)

    def test_plan_day_period(self) -> None:
        self.bot.handle(callback_update("mode:plan"))
        self.bot.handle(callback_update("loc:TK"))

        self.bot.handle(callback_update("period:1"))

        self.assertEqual(self.assistant.calls, [("plan", LOCATION_TK, 1)])

    def test_all_six_modes_produce_status(self) -> None:
        for mode in MODES:
            with self.subTest(mode=mode):
                assistant = FakeAssistant()
                bot = TelegramBot(assistant)
                bot.handle(callback_update(f"mode:{mode}"))
                bot.handle(callback_update("loc:TK"))
                if mode == "plan":
                    messages = bot.handle(callback_update("period:14"))
                else:
                    messages = bot.handle(message_update("тестовый текст"))
                self.assertTrue(
                    any(f"{STATUS_PREFIX} {STATUS_READY}" in item.text for item in messages)
                )
                self.assertEqual(assistant.calls[0][0], mode)

    def test_ideas_with_plan_text_calls_assistant(self) -> None:
        self._choose_mode("ideas")

        self.bot.handle(message_update("План: понедельник — уход за волосами"))

        self.assertEqual(
            self.assistant.calls,
            [("ideas", LOCATION_TK, "План: понедельник — уход за волосами")],
        )

    def test_ideas_without_saved_plan_suggests_quick(self) -> None:
        self._choose_mode("ideas")

        messages = self.bot.handle(message_update("-"))

        self.assertIn("нет сохранённого контент-плана", messages[0].text)
        self.assertIn("Быстрый запрос", messages[0].text)
        self.assertEqual(self.assistant.calls, [])
        self.assertIsNotNone(messages[0].reply_markup)

    def test_draft_passes_variant_count(self) -> None:
        self._choose_mode("draft")

        self.bot.handle(message_update("Идея про маникюр"))

        self.assertEqual(
            self.assistant.calls, [("draft", LOCATION_TK, "Идея про маникюр", 3)]
        )

    def test_assistant_error_is_reported_as_needs_fix(self) -> None:
        class BrokenAssistant(FakeAssistant):
            def quick(self, location_id, request):
                raise RuntimeError("модель недоступна")

        bot = TelegramBot(BrokenAssistant())
        bot.handle(callback_update("mode:quick"))
        bot.handle(callback_update("loc:TK"))

        messages = bot.handle(message_update("запрос"))

        self.assertIn(STATUS_FIX, messages[0].text)
        self.assertIn("модель недоступна", messages[0].text)

    def test_long_answer_is_split(self) -> None:
        assistant = FakeAssistant(text="строка ответа\n" * 900)
        bot = TelegramBot(assistant)
        bot.handle(callback_update("mode:quick"))
        bot.handle(callback_update("loc:TK"))

        messages = bot.handle(message_update("длинный запрос"))

        self.assertGreater(len(messages), 1)
        for item in messages:
            self.assertLessEqual(len(item.text), 4096)

    def test_session_resets_after_answer(self) -> None:
        self.bot.handle(callback_update("mode:quick"))
        self.bot.handle(callback_update("loc:TK"))
        self.bot.handle(message_update("запрос"))

        messages = self.bot.handle(message_update("ещё запрос"))

        self.assertIn("выберите режим и локацию", messages[0].text.lower())

    def test_format_reply_always_contains_status(self) -> None:
        reply = Reply(
            mode="post",
            location_id=LOCATION_TK,
            text="Текст поста без статуса",
            status=STATUS_READY,
        )

        text = format_reply(reply)

        self.assertIn(f"{STATUS_PREFIX} {STATUS_READY}", text)


class ClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.session = Mock()

    def _response(self, status_code: int = 200, payload: dict | None = None):
        response = Mock()
        response.status_code = status_code
        response.text = "error" if status_code >= 400 else ""
        response.json.return_value = payload or {"ok": True, "result": []}
        return response

    def test_get_updates_parses_result(self) -> None:
        self.session.get.return_value = self._response(
            payload={"ok": True, "result": [{"update_id": 7}]}
        )
        client = TelegramClient("token", session=self.session)

        updates = client.get_updates(5, poll_timeout=1)

        self.assertEqual(updates, [{"update_id": 7}])
        request = self.session.get.call_args
        self.assertIn("getUpdates", request.args[0])
        self.assertEqual(request.kwargs["params"]["offset"], 5)

    def test_send_message_posts_markup(self) -> None:
        self.session.post.return_value = self._response(
            payload={"ok": True, "result": {"message_id": 1}}
        )
        client = TelegramClient("token", session=self.session)

        client.send_message(
            100, "Текст", reply_markup={"inline_keyboard": []}
        )

        payload = self.session.post.call_args.kwargs["json"]
        self.assertEqual(payload["chat_id"], 100)
        self.assertEqual(payload["text"], "Текст")
        self.assertIn("reply_markup", payload)

    def test_http_error_raises_telegram_error(self) -> None:
        self.session.get.return_value = self._response(status_code=400)
        client = TelegramClient("token", session=self.session)

        with self.assertRaises(TelegramError):
            client.get_updates(0)

    def test_empty_token_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            TelegramClient("  ")

    def test_split_message_keeps_limit(self) -> None:
        text = "\n".join(f"строка {index}" for index in range(1000))

        parts = split_message(text, limit=500)

        self.assertGreater(len(parts), 1)
        for part in parts:
            self.assertLessEqual(len(part), 500)

    def test_status_constants_match_assistant(self) -> None:
        from rag_assistant.content import assistant as content_assistant

        self.assertEqual(STATUS_READY, content_assistant.STATUS_READY)
        self.assertEqual(STATUS_FIX, content_assistant.STATUS_FIX)


class AppSmokeTests(unittest.TestCase):
    def test_run_bot_sends_answer_and_stops(self) -> None:
        from rag_assistant.bot.app import run_bot

        class FakeClient:
            def __init__(self) -> None:
                self.sent: list[tuple[int, str]] = []
                self.calls = 0

            def get_updates(self, offset=None, *, poll_timeout=25):
                self.calls += 1
                if self.calls == 1:
                    return [message_update("/start")]
                raise KeyboardInterrupt

            def send_message(self, chat_id, text, *, reply_markup=None):
                self.sent.append((chat_id, text))

            def answer_callback_query(self, callback_id: str) -> None:
                return None

        client = FakeClient()
        run_bot(client=client, bot=TelegramBot(FakeAssistant()), poll_timeout=1)

        self.assertEqual(len(client.sent), 1)
        self.assertIn("Контент-ассистент", client.sent[0][1])

    def test_run_bot_requires_token(self) -> None:
        from unittest.mock import patch

        from rag_assistant.bot.app import run_bot

        with patch("rag_assistant.bot.app.TELEGRAM_BOT_TOKEN", ""):
            with self.assertRaises(SystemExit):
                run_bot(client=None, bot=TelegramBot(FakeAssistant()))


if __name__ == "__main__":
    unittest.main()

