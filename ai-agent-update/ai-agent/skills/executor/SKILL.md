---
name: executor
description: Executor skill for calling the real arena and booking HTTP APIs, validating required parameters, and safely executing read/write domain actions.
---

# Executor Skill

Используй этот skill для реального взаимодействия с backend приложения.

Это паттерн `Tool Wrapper`.

Доступные реальные действия:
- `get_list_of_arenas` -> `GET /api/arenas`
- `get_available_arenas` -> `GET /api/arenas` + `GET /api/arenas/{id}/available-slot-dates`
- `get_available_slots` -> `GET /api/arenas/{arena_id}/slots?date=...`
- `get_arena_details` -> найти арену по `id` через список арен
- `create_booking` -> проверить слоты через `GET /api/arenas/{arena_id}/slots?date=...`, затем `POST /api/bookings`
- `get_my_bookings` -> `GET /api/bookings/me`
- `cancel_booking` -> `PATCH /api/bookings/{booking_id}/cancel`

Правила:
- перед вызовом проверяй обязательные параметры;
- не придумывай успешный результат, если API вернул ошибку;
- если данных не хватает, верни `needs_input`;
- для `create_booking`, `get_my_bookings`, `cancel_booking` нужен Bearer token;
- token берется только из `BOOKING_AUTH_TOKEN` или через login по `AGENT_USER_EMAIL`/`AGENT_USER_PASSWORD`;
- не печатай token в пользовательский ответ;
- перед созданием брони обязательно проверь, что выбранные последовательные слоты доступны;
- если слот недоступен, не пытайся создать бронь и верни `needs_input`;
- write-действия разрешены только если Planner явно передал соответствующий action.

Формат создания брони:

```json
{
  "arenaId": 1,
  "date": "2026-04-24",
  "startTime": "15:00",
  "slotCount": 2
}
```

`slotCount` считается по 30-минутным слотам: 1 слот = 30 минут, 2 слота = 1 час.
