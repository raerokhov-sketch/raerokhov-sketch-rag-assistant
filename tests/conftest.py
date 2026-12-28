"""Общие настройки тестов: изоляция от локального .env."""

import importlib

import pytest


class RealApiCallForbidden(RuntimeError):
    """Тест случайно пошёл в реальный OpenAI/ProxyAPI вместо подмены клиента."""


def _forbidden_client(*args, **kwargs):
    raise RealApiCallForbidden(
        "Тест попытался создать реальный OpenAI-клиент. "
        "Подмените create_openai_client или передайте client=... явно."
    )


@pytest.fixture(autouse=True)
def _forbid_real_api(monkeypatch):
    """Ни один тест не должен обращаться к модели или API по сети.

    Модули импортируют ``create_openai_client`` по имени, поэтому заглушка
    ставится и в ``config``, и в каждый модуль, где имя уже связано. Тесты,
    которым клиент нужен, передают его сами (``client=...``).
    """
    from rag_assistant import config

    monkeypatch.setattr(config, "create_openai_client", _forbidden_client)
    for module_name, attribute in (
        ("rag_assistant.content.assistant", "create_openai_client"),
        ("rag_assistant.content.quality_judge", "create_openai_client"),
        ("rag_assistant.content.visual_text_check", "create_openai_client"),
        ("rag_assistant.generation", "create_openai_client"),
        ("rag_assistant.vector_store", "create_openai_client"),
    ):
        try:
            module = importlib.import_module(module_name)
        except Exception:  # noqa: BLE001 — модуль может быть необязательным
            continue
        monkeypatch.setattr(module, attribute, _forbidden_client, raising=False)


@pytest.fixture(autouse=True)
def _isolate_alcohol_policy(monkeypatch):
    """Убирает ALCOHOL_POLICY из окружения перед каждым тестом.

    Иначе локальный .env с ``ALCOHOL_POLICY=soft`` включает политику и ломает
    старые фикстуры. Тесты, которым нужен режим, задают его сами через
    ``monkeypatch.setenv`` уже после этого сброса.
    """
    # config.py читает переменную при импорте в константу (и вызывает
    # load_dotenv). Сначала импортируем его, затем удаляем переменную, чтобы
    # .env не вернул ALCOHOL_POLICY уже после сброса.
    from rag_assistant import config

    monkeypatch.delenv("ALCOHOL_POLICY", raising=False)
    # Рантайм-логика использует content.alcohol.policy_mode() и читает
    # окружение каждый раз (кэша там нет), но константу тоже сбрасываем,
    # чтобы состояние было согласованным.
    monkeypatch.setattr(config, "ALCOHOL_POLICY", "", raising=False)
