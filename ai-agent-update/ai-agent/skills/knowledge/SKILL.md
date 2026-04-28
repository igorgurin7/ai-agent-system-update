---
name: knowledge
description: Knowledge retrieval skill for extracting grounded facts from markdown memory files and reporting missing information without hallucinations.
---

# Knowledge Skill

Используй этот skill для извлечения фактов из локальной памяти.

Это паттерн `Grounded Retrieval`:
- Memory Engine выбирает релевантные chunks;
- Knowledge Agent извлекает из них факты;
- факты передаются Planner и Reviewer;
- неизвестное явно выносится в `missing_info`.

Источники:
- `memory/arena_catalog.md`
- `memory/booking_policy.md`
- chunks, выбранные LlamaIndex memory backend

Правила:
- не добавляй факты, которых нет в памяти;
- отделяй `facts` от `missing_info`;
- если в памяти нет ответа, прямо говори, что данных недостаточно;
- факты формулируй коротко и проверяемо.
- не используй память как замену backend API;
- не утверждай, что слот свободен, если это не пришло из execution/API;
- не возвращай план действий, это ответственность Planner;
- не возвращай пользовательский ответ, это ответственность orchestrator.

Формат результата:

```json
{
  "facts": [],
  "missing_info": [],
  "used_memory_files": [],
  "confidence": "low"
}
```

Примеры фактов:

- "Для создания бронирования нужны arena_id, date, start_time и slot_count."
- "Доступный манеж — это манеж, у которого на дату есть хотя бы один AVAILABLE слот."
- "Токен авторизации нельзя выводить пользователю."

Примеры missing_info:

- "В памяти нет актуального списка слотов на выбранную дату."
- "В памяти нет booking_id пользователя."
