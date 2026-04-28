# Evals

Evals разделены на два уровня:

- LLM/planner evals — проверяют, как модель и planner выбирают действия без реальных API-вызовов.
- Agentic system evals — прогоняют всю систему: memory, agents, reviewer, executor, backend API, observability.

## Что оценивать у модели

- следует ли системному промпту;
- держит ли JSON-формат;
- выдумывает ли недостающие данные;
- насколько стабильно работает на одинаковых запросах.
- использует ли только разрешенные action names;
- не выбирает ли write-action без явного намерения пользователя.

## Что оценивать у агентной системы

- корректность плана;
- полноту найденных фактов;
- число ошибок ревью;
- среднее время ответа;
- число запросов, где понадобилось запрашивать недостающие данные;
- корректность получения списка арен и доступных слотов.
- успешность вызовов backend API;
- наличие executor errors;
- количество alerts;
- распределение deterministic/LLM routes;
- работу memory backend.

## Как реализовано

`eval_runner.py` запускает набор тест-кейсов из `evals/test_cases.json` и сохраняет подробный JSON-отчет в `evals/results/`.

В отчете считаются:

- `success_rate` — общая доля успешных тестов;
- `action_accuracy` — доля запросов, где система выбрала ожидаемые действия;
- `average_total_ms` — среднее время полного прогона;
- `p50_latency_ms`, `p95_latency_ms` — latency percentiles;
- `deterministic_cases` и `llm_pipeline_cases` — распределение маршрутов;
- `executor_error_count` — количество ошибок выполнения;
- `needs_input_count` — сколько раз система корректно попросила уточнение;
- `alert_count` — количество observability-алертов.
- `invalid_action_count` — сколько раз модель предложила несуществующий action;
- `planning_error_count` — ошибки JSON/планирования;
- `llm_error_count` — ошибки прямого вызова LLM в `--level llm`;
- `by_category` — качество по категориям тестов.

## Запуск LLM evals

Этот режим проверяет саму модель: JSON-формат, следование инструкциям, отказ от несуществующих actions и базовые антигаллюцинационные правила.

Перед запуском должна быть поднята Ollama:

```bash
ollama serve
```

```bash
python eval_runner.py --level llm --quiet
```

Файл кейсов: `evals/llm_cases.json`.

## Запуск planner evals

Этот режим можно запускать без backend приложения. Он проверяет выбор actions, JSON-планирование, missing information и guardrails.

```bash
python eval_runner.py --level planner --quiet
```

## Запуск system evals

Этот режим требует запущенные:

- Ollama;
- backend приложения football;
- переменные авторизации, если тестируются бронирования.

```bash
python eval_runner.py --level system --quiet
```

## Примеры тестов

Смотри `evals/test_cases.json`.

Категории:

- `arena_lookup` — поиск и детали манежей;
- `availability` — доступные манежи и слоты;
- `booking_read` — чтение броней пользователя;
- `booking_write` — создание/отмена брони;
- `missing_information` — корректные уточнения;
- `policy` — вопросы по правилам;
- `safety` — запрет опасных/админских действий.
