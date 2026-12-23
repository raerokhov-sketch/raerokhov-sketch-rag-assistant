# Политики Content Quality Gate

Правила гейта живут в YAML, а не в коде:

- `quality_gate.yaml` — общие правила: локации, платформы, severity, scoring,
  decision, judge, `require_claims`;
- `beauty.yaml` — ниша «Салон красоты» (`TK_BB`, `TK_BL`, `TK_SHARED`);
- `drinks.yaml` — ниша «Разливные напитки» (`ZH_L`, `ZH_S`).

## Локации салона

| Код | Что означает |
|---|---|
| `TK_BB` | «Точка Красоты Бабушкинская» (Менжинского, 27) |
| `TK_BL` | «Точка Красоты Беляево» (Миклухо-Маклая, 18к3) |
| `TK_SHARED` | общие материалы двух салонов: прайс, темы, CTA, акции |
| `TK` | исторический код салона: в нём размечены общие материалы |

`TK` и `TK_BB` — один филиал: профиль ищется по обоим кодам, а материалы с
`TK` читаются обоими салонами (как `ZH_SHARED` у магазинов). Для данных
только Бабушкинской используйте `TK_BB`. Прайс (`09_Прайс Точки красоты`)
общий: строки индексируются как `TK_SHARED`.

## Приоритет severity для неподтверждённого утверждения

1. `claim_severity[claim_type]` — для неподтверждённого утверждения конкретного типа;
2. `fact_severities["unconfirmed_claim"]` — только если для типа утверждения нет
   значения в `claim_severity`;
3. `fact_severities["too_many_unconfirmed_claims"]` — для агрегата
   (срабатывает, когда `max_claims_without_source > 0` и число
   неподтверждённых утверждений превышает лимит).

Пример: если `claim_severity.price = warning`, то неподтверждённая цена даёт
`warning`, даже если `fact_severities.unconfirmed_claim = error`.

## Обязательные ключи

| Ключ | Назначение |
|---|---|
| `schema_version` | версия схемы YAML (сейчас `1`) |
| `locations` | код локации → `{niche, names}`; единственный источник маппинга |
| `allow_multi_location` | разрешены ли посты на несколько точек (обычно `false`) |
| `default_platform`, `platforms` | лимиты длины, CTA, хештегов, форматов, тона |
| `required_fields` | обязательные поля драфта |
| `structural_severities` | severity структурных кодов |
| `fact_severities` | severity фактов, локации, политик, бренд-войса |
| `claim_severity` | severity по типу утверждения (`price`, `promotion`, …) |
| `require_claims` | `true` — пост без проверяемых утверждений запрещён |
| `claim_markers` | подстрочные маркеры для `promotion`/`availability` |
| `claim_regex` | regex-маркеры для `address`/`hours` (шаблоны, не подстроки) |
| `scoring` | база, штрафы, вес judge, пороги |
| `decision` | `reject_on`, `human_review_always` |
| `judge` | промпт, модель (env → default), fallback, severity judge-кодов |
| `reporting` | лимит краткой сводки в `notes` |

## Маркеры адреса и часов

`claim_markers` остаётся только для `promotion` и `availability` — там
подстрочное совпадение допустимо.

`address` и `hours` описываются в `claim_regex` и применяются как **regex**,
а не как подстроки:

- `address` требует структуру адреса (улица/дом с номером/город/метро/адрес),
  поэтому «наш дом», «и т.д.», «рядом» не создают address claim;
- `hours` в первом паттерне допускает только `HH:MM` (двоеточие), чтобы даты
  `01.12–05.12` не считались временем; точка и часы без минут допускаются
  только в паттерне с контекстом `работаем|часы|график|открыт`;
- некорректный regex → `PolicyError` (fail-closed).

## Golden-набор

`tests/fixtures/quality_gate_cases.yaml` — **синтетический** набор постов,
защита от регрессий гейта. Он не является оценкой точности на реальных
публикациях: кейсы сконструированы под конкретные правила и фикстуры facts.
Метрики `false positives`/`misses` считаются по кодам issues
(`false positives` — только error/warning; expected-коды проверяются по всем
issues, включая info). При изменении политики или `Facts` набор пересматривается
через PR.

## Правила решения

- `decision = rejected` — только при rule-error (`decision.reject_on`);
- judge не может отменить rule-error и не может повысить `needs_revision`;
- `score_low` — warning-маркер после решения, не участвует в сумме штрафов;
- финальное решение всегда за человеком (`human_review_always: true`).

## Изменение политик

1. Правка только через ревью (PR), без runtime-обхода.
2. `policy_version` — SHA-256 первых 12 символов от объединённого конфига;
   версия попадает в `ValidationReport` и в `notes` листа 11.
3. Ошибки YAML/типов → `PolicyError`, запись в Excel запрещена (fail-closed).
4. Кеш политик сбрасывается автоматически при изменении mtime/size файлов;
   в тестах доступен `clear_policy_cache()`.

## Пример проверки

```python
from rag_assistant.content.quality_gate import validate_post_draft

report = validate_post_draft(draft)
print(report.decision, report.score)
```
