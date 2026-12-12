"""Оценка качества RAG-системы через RAGAS на бизнес-наборе вопросов."""

from collections.abc import Sequence

from rag_assistant.config import (
    CHAT_MODEL,
    EMBEDDING_MODEL,
    OPENAI_BASE_URL,
    require_api_key,
)
from rag_assistant.content.safety import check_text
from rag_assistant.knowledge.locations import LOCATION_TK, LOCATION_ZH_L, LOCATION_ZH_S
from rag_assistant.pipeline import answer_question_with_context

# 16 бизнес-вопросов: 8 для салона и 8 для магазина.
EVALUATION_CASES = (
    (
        "Сколько стоит женская стрижка длиной до 25 см?",
        LOCATION_TK,
        "950",
        "Женская стрижка (длина до 25 см) стоит 950 ₽ у мастера и 1050 ₽ "
        "у старшего мастера.",
    ),
    (
        "Сколько стоит детская стрижка до 7 лет?",
        LOCATION_TK,
        "900",
        "Детская стрижка до 7 лет стоит 900 ₽ у мастера и 1050 ₽ у старшего мастера.",
    ),
    (
        "Сколько стоит глубокое бикини?",
        LOCATION_TK,
        "1950",
        "Глубокое бикини стоит 1950 ₽, статус услуги — активна.",
    ),
    (
        "Сколько стоит пилинг для лица?",
        LOCATION_TK,
        "3200",
        "Пилинг для лица стоит 3200 ₽, но услуга имеет статус «Скоро».",
    ),
    (
        "Сколько стоит мелирование всей головы у старшего мастера?",
        LOCATION_TK,
        "6800",
        "Мелирование всей головы стоит 5800 ₽ у мастера и 6800 ₽ у старшего мастера.",
    ),
    (
        "Что входит в акцию СИСТЕМА СИЯЙ и сколько она стоит?",
        LOCATION_TK,
        "6000",
        "Акция «СИСТЕМА СИЯЙ» стоит 6000 ₽ и включает стрижку, укладку, "
        "окрашивание в один тон и маску с гиалуроновой кислотой; при длине "
        "от 50 см доплата 1000 ₽.",
    ),
    (
        "Какая скидка на первый визит?",
        LOCATION_TK,
        "20%",
        "Скидка 20% на первый визит для новых гостей; скидки не суммируются "
        "и не распространяются на комплексы.",
    ),
    (
        "До скольки работает салон и как записаться?",
        LOCATION_TK,
        "10:00–22:00",
        "Салон работает с 10:00 до 22:00; записаться можно в Telegram "
        "@tochkamenzhinskogo или онлайн: https://n1411846.yclients.ru.",
    ),
    (
        "Сколько стоит литр безалкогольного пива Старовар?",
        LOCATION_ZH_L,
        "228",
        "Безалкогольное пиво «Старовар Безалкогольное 0%» стоит 228 ₽ за литр.",
    ),
    (
        "Какие веники для бани есть и сколько стоят?",
        LOCATION_ZH_L,
        "700",
        "Дубовый веник — 700 ₽, эвкалиптовый — 500 ₽, берёзовый — 550 ₽.",
    ),
    (
        "Какие наживки есть для рыбалки?",
        LOCATION_ZH_L,
        "Опарыш",
        "В ассортименте есть опарыш белый и красный по 45 ₽, червь за 100 ₽ "
        "и дендробена за 150 ₽.",
    ),
    (
        "Сколько стоит опарыш?",
        LOCATION_ZH_L,
        "45",
        "Опарыш белый и опарыш красный стоят по 45 ₽.",
    ),
    (
        "Что есть из разливных напитков?",
        LOCATION_ZH_L,
        "розлив",
        "В базе 39 позиций направления «розлив», например IPA Starovar "
        "за 350 ₽ за литр.",
    ),
    (
        "Есть ли живые раки?",
        LOCATION_ZH_L,
        "раки",
        "В базе есть направление «раки» с двумя позициями, но наличие "
        "не подтверждено: его нужно уточнять перед поездкой.",
    ),
    (
        "Где находится магазин в Скрипово?",
        LOCATION_ZH_S,
        "Лесная",
        "Магазин в Скрипово: Тульская область, д. Скрипово, ул. Лесная, 65Б, "
        "часы работы 11:00–21:00.",
    ),
    (
        "Какие акции действуют в Лукьяново?",
        LOCATION_ZH_L,
        "От 3 литров пенного дешевле",
        "В Лукьяново действуют акции «От 3 литров пенного дешевле» и "
        "«Экономия при предзаказе»: скидка 10% до 31.12.2027.",
    ),
)
EVALUATION_QUESTIONS = [case[0] for case in EVALUATION_CASES]
GROUND_TRUTHS = {case[0]: case[3] for case in EVALUATION_CASES}
EXPECTED_FACTS = {case[0]: case[2] for case in EVALUATION_CASES}
QUESTION_LOCATIONS = {case[0]: case[1] for case in EVALUATION_CASES}



def prepare_dataset(questions: Sequence[str]):
    """Подготавливает ответы, найденный контекст и эталонные ответы для RAGAS."""
    from datasets import Dataset

    questions_list = []
    answers_list = []
    contexts_list = []
    ground_truths_list = []
    
    print("Получение ответов от ассистента...")
    
    for i, question in enumerate(questions, 1):
        print(f"  Обработка вопроса {i}/{len(questions)}: {question}")
        
        answer, context = answer_question_with_context(question)

        questions_list.append(question)
        answers_list.append(answer)
        contexts_list.append([chunk.text for chunk in context])
        ground_truths_list.append(GROUND_TRUTHS.get(question, ""))

    dataset_dict = {
        "question": questions_list,
        "answer": answers_list,
        "contexts": contexts_list,
        "ground_truth": ground_truths_list,
    }
    return Dataset.from_dict(dataset_dict)


LOCATION_TOKENS = {
    LOCATION_TK: ("точка красоты", "салон"),
    LOCATION_ZH_L: ("лукьяново",),
    LOCATION_ZH_S: ("скрипово",),
}


def business_checks(dataset) -> dict[str, int]:
    """Детерминированные бизнес-проверки помимо метрик RAGAS.

    Считает: найден ли ожидаемый факт, соблюдена ли локация и нет ли
    критичных нарушений правил безопасности.
    """
    rows = dataset.to_dict() if hasattr(dataset, "to_dict") else dict(dataset)
    questions = list(rows.get("question", []))
    answers = list(rows.get("answer", []))
    contexts = list(rows.get("contexts", []))

    fact_hits = 0
    location_ok = 0
    safety_clean = 0
    for question, answer, context in zip(questions, answers, contexts):
        expected = EXPECTED_FACTS.get(question, "")
        if expected and expected.lower() in str(answer).lower():
            fact_hits += 1

        location = QUESTION_LOCATIONS.get(question)
        tokens = LOCATION_TOKENS.get(location or "", ())
        haystack = f"{answer} {' '.join(map(str, context))}".lower()
        if tokens and any(token in haystack for token in tokens):
            location_ok += 1

        if location and not any(
            issue.critical
            for issue in check_text(str(answer), location_id=location)
        ):
            safety_clean += 1

    return {
        "total": len(questions),
        "fact_hits": fact_hits,
        "location_ok": location_ok,
        "safety_clean": safety_clean,
    }


def print_business_checks(dataset) -> None:
    """Печатает результаты детерминированных бизнес-проверок."""
    try:
        stats = business_checks(dataset)
    except Exception as exc:  # набор может быть неполным в тестах
        print(f"\nБизнес-проверки пропущены: {exc}")
        return
    total = stats["total"] or 1
    print("\n" + "=" * 60)
    print("БИЗНЕС-ПРОВЕРКИ (без LLM)")
    print("=" * 60)
    print(
        f"Ожидаемый факт найден в ответе: "
        f"{stats['fact_hits']}/{stats['total']}"
    )
    print(f"Локация соблюдена: {stats['location_ok']}/{stats['total']}")
    print(
        "Без критичных нарушений безопасности: "
        f"{stats['safety_clean']}/{stats['total']}"
    )
    print(f"Доля ответов без нарушений: {stats['safety_clean'] / total:.0%}")


def evaluate_rag_system():
    """
    Основная функция оценки RAG-системы
    """
    try:
        from langchain_openai import OpenAIEmbeddings, ChatOpenAI
        from ragas import evaluate
        from ragas.embeddings import LangchainEmbeddingsWrapper
        from ragas.llms import LangchainLLMWrapper
        from ragas.metrics import AnswerRelevancy, ContextPrecision, Faithfulness
    except ImportError as exc:
        raise RuntimeError(
            "Не удалось загрузить RAGAS и LangChain. Установите совместимые "
            "зависимости командой: pip install -r requirements.txt"
        ) from exc

    print("=" * 60)
    print("Оценка качества RAG-системы через RAGAS")
    print("=" * 60)

    # Подготавливаем датасет
    dataset = prepare_dataset(EVALUATION_QUESTIONS)
    print_business_checks(dataset)
    
    print("\nЗапуск оценки метрик...")
    print("Метрики: faithfulness, answer_relevancy, context_precision")
    
    openai_api_key = require_api_key()

    # Оба клиента RAGAS используют тот же ProxyAPI endpoint, что и RAG.
    langchain_embeddings = OpenAIEmbeddings(
        model=EMBEDDING_MODEL,
        api_key=openai_api_key,
        base_url=OPENAI_BASE_URL,
    )
    langchain_llm = ChatOpenAI(
        model=CHAT_MODEL,
        api_key=openai_api_key,
        base_url=OPENAI_BASE_URL,
        temperature=0,
    )
    ragas_embeddings = LangchainEmbeddingsWrapper(langchain_embeddings)
    ragas_llm = LangchainLLMWrapper(langchain_llm)
    metrics_to_use = [
        Faithfulness(llm=ragas_llm),
        AnswerRelevancy(llm=ragas_llm, embeddings=ragas_embeddings),
        ContextPrecision(llm=ragas_llm),
    ]
    
    # Запускаем оценку
    result = evaluate(
        dataset=dataset,
        metrics=metrics_to_use,
    )
    
    # Выводим результаты
    print("\n" + "=" * 60)
    print("РЕЗУЛЬТАТЫ ОЦЕНКИ")
    print("=" * 60)
    
    # RAGAS хранит построчные результаты в result.scores.
    import math

    scores = result.scores

    for metric, description in [
        ("faithfulness", "верность ответа"),
        ("answer_relevancy", "релевантность ответа"),
        ("context_precision", "точность контекста"),
    ]:
        values = [
            float(row[metric])
            for row in scores
            if row.get(metric) is not None and not math.isnan(float(row[metric]))
        ]
        if values:
            average = sum(values) / len(values)
            print(f"\n{metric} ({description}): {average:.4f}")
        else:
            print(f"\n{metric} ({description}): не удалось вычислить")

    print("\n" + "=" * 60)
    print("ДЕТАЛИ ПО ВОПРОСАМ")
    print("=" * 60)

    for i, question in enumerate(EVALUATION_QUESTIONS):
        print(f"\nВопрос {i + 1}: {question}")
        if i >= len(scores):
            print("  Для вопроса нет результата")
            continue

        for metric in ("faithfulness", "answer_relevancy", "context_precision"):
            value = scores[i].get(metric)
            if value is None or math.isnan(float(value)):
                print(f"  {metric}: не удалось вычислить")
            else:
                print(f"  {metric}: {float(value):.4f}")

if __name__ == "__main__":
    evaluate_rag_system()
