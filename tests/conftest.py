"""Общие настройки тестов: изоляция от локального .env."""

import pytest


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
