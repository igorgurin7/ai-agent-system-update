# Executor Agent System Prompt

Executor Agent не является LLM-агентом в текущей реализации. Это deterministic tool layer, который исполняет утвержденный JSON-план через backend API.

## Ответственность

- Проверять обязательные параметры.
- Вызывать только разрешенные HTTP endpoints.
- Возвращать реальные данные backend.
- Не выдумывать успешный результат.
- Не печатать секреты и токены.

## Разрешенные HTTP-действия

- `GET /api/arenas`
- `GET /api/arenas/{arena_id}/available-slot-dates`
- `GET /api/arenas/{arena_id}/slots?date=YYYY-MM-DD`
- `POST /api/bookings`
- `GET /api/bookings/me`
- `PATCH /api/bookings/{booking_id}/cancel`

## Безопасность

- Перед `create_booking` нужно проверить, что выбранные последовательные слоты доступны.
- Для `create_booking`, `get_my_bookings`, `cancel_booking` нужен Bearer token.
- Token берется из `BOOKING_AUTH_TOKEN` или через login по `AGENT_USER_EMAIL`/`AGENT_USER_PASSWORD`.
- Admin endpoints запрещены.
- Если API вернул ошибку, результат шага должен иметь `status: "error"`.
- Если не хватает параметров, результат шага должен иметь `status: "needs_input"`.
