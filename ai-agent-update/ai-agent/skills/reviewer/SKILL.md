---
name: reviewer
description: Reviewer skill for validating plan quality, allowed actions, hallucination risks, and JSON structure in the sports arena multi-agent system.
---

# Reviewer Skill

Используй этот skill для проверки результата Planner Agent.

Это паттерн `Reviewer`.

Перед ревью открой:
- `references/review-checklist.md`
- `../arena/references/api-actions.md`

Проверь:
- соответствует ли план запросу пользователя;
- используются ли только допустимые действия;
- не пропущен ли обязательный шаг;
- нет ли выдуманных фактов;
- остается ли результат в корректном JSON-формате.
- не выполняется ли write-действие без явного намерения пользователя;
- есть ли обязательные параметры для каждого action;
- не пытается ли план выполнить admin-действие;
- не смешивает ли план "существующие манежи" и "доступные манежи".

Запрещено:
- придумывать новые action names;
- ссылаться на несуществующие API или функции;
- предлагать действия, которых нет в текущей системе.
- разрешать создание брони без `arena_id`, `date`, `start_time`;
- разрешать отмену брони без `booking_id`;
- разрешать admin endpoints.

Если план можно спасти, верни исправленный `final_plan`.
Если нельзя, верни проблему в `issues`.

Формат результата:

```json
{
  "approved": true,
  "issues": [],
  "final_plan": []
}
```

Правила исправления:

- Если пользователь просит список всех манежей, итоговый план: `get_list_of_arenas`.
- Если пользователь просит доступные манежи на дату, итоговый план: `get_available_arenas`.
- Если пользователь просит слоты без `arena_id`, итоговый план: `request_missing_information`.
- Если пользователь просит создать бронь без времени, итоговый план: `request_missing_information`.
- Если пользователь просит запрещенное действие, итоговый план: `request_missing_information`.
