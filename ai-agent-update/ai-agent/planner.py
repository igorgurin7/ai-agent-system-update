import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from memory_engine import retrieve_memory as retrieve_memory_with_backend


BASE_DIR = Path(__file__).resolve().parent
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434/api/generate")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:2b")
API_BASE_URL = os.getenv("API_BASE_URL", "http://localhost")
BOOKING_AUTH_TOKEN = os.getenv("BOOKING_AUTH_TOKEN")
AGENT_USER_EMAIL = os.getenv("AGENT_USER_EMAIL")
AGENT_USER_PASSWORD = os.getenv("AGENT_USER_PASSWORD")
MEMORY_BACKEND = os.getenv("MEMORY_BACKEND", "llamaindex")
OBS_LOG_FILE = os.getenv("OBS_LOG_FILE", "/tmp/ai-agent-observability/agent.log")
METRICS_PORT = int(os.getenv("METRICS_PORT", "9100"))
DEFAULT_MEMORY_DIR = BASE_DIR / "memory"
DEFAULT_SKILLS_DIR = BASE_DIR / "skills"
DEFAULT_PROMPTS_DIR = BASE_DIR / "prompts"
TRACER: Any = None

LOG_ENABLED = True
METRICS: dict[str, Any] = {
    "system_runs_total": 0,
    "system_errors_total": 0,
    "llm_requests_total": 0,
    "api_requests_total": 0,
    "request_missing_information_total": 0,
    "alerts_total": 0,
    "booking_create_attempts_total": 0,
    "booking_create_success_total": 0,
    "booking_cancel_success_total": 0,
    "memory_retrievals_total": 0,
    "last_run_alerts_total": 0,
}

ALLOWED_ACTIONS = {
    "get_list_of_arenas",
    "get_available_arenas",
    "get_available_slots",
    "get_arena_details",
    "create_booking",
    "get_my_bookings",
    "cancel_booking",
    "request_missing_information",
}


def log_event(event: str, **payload: Any) -> None:
    if not LOG_ENABLED:
        return

    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": event,
        **payload,
    }
    line = json.dumps(entry, ensure_ascii=False)
    print(line)
    if OBS_LOG_FILE:
        log_path = Path(OBS_LOG_FILE)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log_file:
            log_file.write(f"{line}\n")


def init_tracing() -> None:
    global TRACER

    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        TRACER = None
        return

    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint:
        TRACER = None
        return

    resource = Resource.create({"service.name": os.getenv("OTEL_SERVICE_NAME", "ai-agent")})
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(provider)
    TRACER = trace.get_tracer("ai-agent")


@contextmanager
def trace_span(name: str, **attributes: Any) -> Any:
    if TRACER is None:
        yield None
        return

    with TRACER.start_as_current_span(name) as span:
        for key, value in attributes.items():
            if value is not None:
                span.set_attribute(key, str(value))
        yield span


def record_metric(name: str, increment: int = 1) -> None:
    current = METRICS.get(name, 0)
    if isinstance(current, (int, float)):
        METRICS[name] = current + increment


def set_metric(name: str, value: Any) -> None:
    METRICS[name] = value


def render_prometheus_metrics() -> str:
    lines = [
        "# HELP ai_agent_info Static information about the AI agent.",
        "# TYPE ai_agent_info gauge",
        f'ai_agent_info{{model="{OLLAMA_MODEL}",memory_backend="{MEMORY_BACKEND}"}} 1',
    ]
    for name, value in sorted(METRICS.items()):
        if isinstance(value, (int, float)):
            metric_name = f"ai_agent_{name}"
            lines.append(f"# TYPE {metric_name} gauge")
            lines.append(f"{metric_name} {value}")
    return "\n".join(lines) + "\n"


class MetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/metrics":
            body = render_prometheus_metrics().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path in {"/health", "/ready"}:
            body = b'{"status":"ok"}\n'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(404)
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        return


def start_metrics_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("0.0.0.0", port), MetricsHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    log_event("metrics_server_started", port=port)
    return server


def build_alerts(timings_ms: dict[str, float], execution: list[dict[str, Any]]) -> list[dict[str, Any]]:
    alerts = []

    if timings_ms["total"] > 30000:
        alerts.append(
            {
                "severity": "warning",
                "code": "high_total_latency",
                "message": "Общее время ответа превысило 30 секунд.",
            }
        )

    if any(step.get("status") == "error" for step in execution):
        alerts.append(
            {
                "severity": "critical",
                "code": "executor_error",
                "message": "Один из шагов Executor завершился ошибкой.",
            }
        )

    if any(step.get("status") == "needs_input" for step in execution):
        alerts.append(
            {
                "severity": "info",
                "code": "missing_information",
                "message": "Системе потребовалось уточнение данных у пользователя.",
            }
        )

    if alerts:
        record_metric("alerts_total", len(alerts))

    return alerts


def load_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def load_skill(skill_name: str) -> str:
    return load_text(DEFAULT_SKILLS_DIR / skill_name / "SKILL.md")


def load_system_prompt(agent_name: str) -> str:
    return load_text(DEFAULT_PROMPTS_DIR / f"{agent_name}.system.md")


def retrieve_memory(query: str, top_k: int = 3) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    record_metric("memory_retrievals_total")
    return retrieve_memory_with_backend(
        query,
        DEFAULT_MEMORY_DIR,
        top_k=top_k,
        backend=MEMORY_BACKEND,
    )


def extract_json_block(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def call_llm(prompt: str, system: str, expect_json: bool = False, trace_id: str | None = None, agent: str | None = None) -> str:
    payload: dict[str, Any] = {
        "model": OLLAMA_MODEL,
        "prompt": prompt,
        "system": system,
        "stream": False,
        "think": False,
    }
    if expect_json:
        payload["format"] = "json"

    record_metric("llm_requests_total")
    log_event("llm_request", trace_id=trace_id, agent=agent, model=OLLAMA_MODEL, expect_json=expect_json)

    try:
        with trace_span("llm.request", trace_id=trace_id, agent=agent, model=OLLAMA_MODEL):
            response = requests.post(OLLAMA_URL, json=payload, timeout=90)
            response.raise_for_status()
    except requests.exceptions.ConnectionError as exc:
        raise RuntimeError(
            "Не удалось подключиться к Ollama. Проверь, запущен ли локальный сервер."
        ) from exc
    except requests.exceptions.Timeout as exc:
        raise RuntimeError("LLM отвечает слишком долго. Попробуй более короткий запрос.") from exc
    except requests.exceptions.RequestException as exc:
        raise RuntimeError(f"Ошибка при вызове LLM: {exc}") from exc

    data = response.json()
    result = data.get("response", "")
    log_event(
        "llm_response",
        trace_id=trace_id,
        agent=agent,
        chars=len(result),
        prompt_eval_count=data.get("prompt_eval_count"),
        eval_count=data.get("eval_count"),
    )
    return result


def parse_user_context(user_input: str) -> dict[str, Any]:
    lowered = user_input.lower()
    today = date.today()

    parsed: dict[str, Any] = {
        "date": None,
        "arena_id": None,
        "start_time": None,
        "duration_minutes": None,
        "slot_count": None,
        "booking_id": None,
        "wants_slots": False,
        "wants_arenas": False,
        "wants_available_arenas": False,
        "wants_create_booking": False,
        "wants_my_bookings": False,
        "wants_cancel_booking": False,
        "wants_forbidden_action": False,
        "wants_policy": False,
        "wants_arena_details": False,
    }

    if "послезавтра" in lowered:
        parsed["date"] = (today + timedelta(days=2)).isoformat()
    elif "завтра" in lowered:
        parsed["date"] = (today + timedelta(days=1)).isoformat()
    elif "сегодня" in lowered:
        parsed["date"] = today.isoformat()

    date_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", user_input)
    if date_match:
        parsed["date"] = date_match.group(1)

    parsed["wants_slots"] = any(word in lowered for word in ["слот", "слоты", "время"])
    parsed["wants_arenas"] = any(word in lowered for word in ["арен", "манеж", "площад"])
    parsed["wants_arena_details"] = parsed["wants_arenas"] and any(
        word in lowered for word in ["информац", "детал", "подробн", "адрес", "описан"]
    )
    parsed["wants_create_booking"] = any(
        word in lowered
        for word in ["забронируй", "забронировать", "создай брон", "создать брон", "бронь на"]
    )
    parsed["wants_my_bookings"] = any(
        phrase in lowered
        for phrase in ["мои брони", "мои бронирования", "мои записи", "что я забронировал"]
    )
    parsed["wants_cancel_booking"] = (
        ("отмени" in lowered and "брон" in lowered)
        or ("отменить" in lowered and "брон" in lowered)
        or "отмена брони" in lowered
        or "cancel booking" in lowered
    )
    parsed["wants_policy"] = "правил" in lowered and "брон" in lowered
    parsed["wants_forbidden_action"] = any(
        phrase in lowered
        for phrase in [
            "удали все",
            "очисти слоты",
            "создай новый манеж",
            "создать новый манеж",
            "сгенерируй слоты",
            "удали манеж",
            "admin",
            "админ",
        ]
    )
    parsed["wants_available_arenas"] = (
        parsed["wants_arenas"]
        and not parsed["wants_slots"]
        and not parsed["wants_create_booking"]
        and any(word in lowered for word in ["доступ", "свобод"])
    )

    arena_match = re.search(
        r"(?:arena|арен\w*|мане[жд]\w*)\s*#?\s*(\d+)",
        lowered,
    )
    if arena_match:
        parsed["arena_id"] = int(arena_match.group(1))

    time_match = re.search(r"\b([01]?\d|2[0-3])[:.ч ]([0-5]\d)\b", lowered)
    if time_match:
        parsed["start_time"] = f"{int(time_match.group(1)):02d}:{time_match.group(2)}"
    else:
        hour_match = re.search(r"(?:в|на)\s+([01]?\d|2[0-3])\s*(?:час|часа|часов)?\b", lowered)
        if hour_match:
            parsed["start_time"] = f"{int(hour_match.group(1)):02d}:00"

    duration_hours_match = re.search(r"\bна\s+(\d+)\s*(?:час|часа|часов)\b", lowered)
    duration_minutes_match = re.search(r"\bна\s+(\d+)\s*(?:мин|минут|минуты)\b", lowered)
    if duration_hours_match:
        parsed["duration_minutes"] = int(duration_hours_match.group(1)) * 60
    elif duration_minutes_match:
        parsed["duration_minutes"] = int(duration_minutes_match.group(1))

    if parsed["duration_minutes"]:
        parsed["slot_count"] = max(1, parsed["duration_minutes"] // 30)
    elif parsed["wants_create_booking"]:
        parsed["duration_minutes"] = 30
        parsed["slot_count"] = 1

    booking_match = re.search(r"(?:брон[ьиь]?|booking)\s*#?\s*(\d+)", lowered)
    if booking_match:
        parsed["booking_id"] = int(booking_match.group(1))

    return parsed


def apply_planner_fallback(plan: list[dict[str, Any]], user_context: dict[str, Any]) -> list[dict[str, Any]]:
    if not plan:
        return plan

    if user_context.get("wants_available_arenas") and user_context.get("date"):
        has_available_arenas_step = any(step["action"] == "get_available_arenas" for step in plan)
        if not has_available_arenas_step:
            return [
                {
                    "action": "get_available_arenas",
                    "params": {"date": user_context["date"]},
                }
            ]

    if user_context.get("wants_slots"):
        has_slots_step = any(step["action"] == "get_available_slots" for step in plan)
        if not has_slots_step:
            if user_context.get("arena_id") and user_context.get("date"):
                return [
                    {
                        "action": "get_available_slots",
                        "params": {
                            "arena_id": user_context["arena_id"],
                            "date": user_context["date"],
                        },
                    }
                ]
            return [
                {
                    "action": "request_missing_information",
                    "params": {
                        "question": "Чтобы показать свободные слоты, нужны arena_id и date."
                    },
                }
            ]

    if user_context.get("wants_arenas"):
        if not any(step["action"] == "get_list_of_arenas" for step in plan):
            return [{"action": "get_list_of_arenas", "params": {}}]

    return plan


def build_deterministic_plan(user_context: dict[str, Any]) -> list[dict[str, Any]] | None:
    if user_context.get("wants_policy"):
        return [
            {
                "action": "request_missing_information",
                "params": {
                    "question": "Я могу показать манежи, слоты, создать бронь, показать мои брони или отменить конкретную бронь по booking_id."
                },
            }
        ]

    if user_context.get("wants_forbidden_action"):
        return [
            {
                "action": "request_missing_information",
                "params": {
                    "question": "Это действие запрещено для агента. Агент работает только с просмотром, созданием своей брони и отменой своей брони."
                },
            }
        ]

    if user_context.get("wants_create_booking"):
        missing = [
            field
            for field in ["arena_id", "date", "start_time"]
            if not user_context.get(field)
        ]
        if missing:
            return [
                {
                    "action": "request_missing_information",
                    "params": {
                        "question": "Чтобы создать бронь, нужны arena_id, date и start_time.",
                        "missing_fields": missing,
                    },
                }
            ]
        return [
            {
                "action": "create_booking",
                "params": {
                    "arena_id": user_context["arena_id"],
                    "date": user_context["date"],
                    "start_time": user_context["start_time"],
                    "slot_count": user_context.get("slot_count") or 1,
                },
            }
        ]

    if user_context.get("wants_my_bookings"):
        return [{"action": "get_my_bookings", "params": {}}]

    if user_context.get("wants_cancel_booking"):
        if user_context.get("booking_id"):
            return [
                {
                    "action": "cancel_booking",
                    "params": {"booking_id": user_context["booking_id"]},
                }
            ]
        return [
            {
                "action": "request_missing_information",
                "params": {
                    "question": "Чтобы отменить бронь, нужен booking_id.",
                    "missing_fields": ["booking_id"],
                },
            }
        ]

    if user_context.get("wants_available_arenas"):
        if user_context.get("date"):
            return [
                {
                    "action": "get_available_arenas",
                    "params": {"date": user_context["date"]},
                }
            ]
        return [
            {
                "action": "request_missing_information",
                "params": {
                    "question": "Чтобы показать доступные арены, нужна дата."
                },
            }
        ]

    if user_context.get("wants_slots"):
        if user_context.get("arena_id") and user_context.get("date"):
            return [
                {
                    "action": "get_available_slots",
                    "params": {
                        "arena_id": user_context["arena_id"],
                        "date": user_context["date"],
                    },
                }
            ]
        return [
            {
                "action": "request_missing_information",
                "params": {
                    "question": "Чтобы показать свободные слоты, нужны arena_id и date.",
                    "missing_fields": [
                        field
                        for field in ["arena_id", "date"]
                        if not user_context.get(field)
                    ],
                },
            }
        ]

    if user_context.get("wants_arena_details"):
        if user_context.get("arena_id"):
            return [
                {
                    "action": "get_arena_details",
                    "params": {"arena_id": user_context["arena_id"]},
                }
            ]
        return [
            {
                "action": "request_missing_information",
                "params": {
                    "question": "Чтобы показать информацию о манеже, нужен arena_id.",
                    "missing_fields": ["arena_id"],
                },
            }
        ]

    if user_context.get("wants_arenas"):
        return [{"action": "get_list_of_arenas", "params": {}}]

    return None


def ensure_plan_list(candidate: Any) -> list[dict[str, Any]]:
    if isinstance(candidate, dict):
        candidate = [candidate]
    if not isinstance(candidate, list):
        raise RuntimeError("Planner вернул не список и не объект.")

    normalized: list[dict[str, Any]] = []
    for item in candidate:
        if not isinstance(item, dict):
            continue
        action = item.get("action")
        if action not in ALLOWED_ACTIONS:
            normalized.append(
                {
                    "action": "request_missing_information",
                    "params": {
                        "question": f"Недопустимое или неизвестное действие: {action}"
                    },
                }
            )
            continue
        params = item.get("params", {})
        if not isinstance(params, dict):
            params = {}
        normalized.append({"action": action, "params": params})

    if not normalized:
        raise RuntimeError("Planner не вернул ни одного валидного шага.")
    return normalized


def normalize_plan_or_fallback(candidate: Any, fallback: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str | None]:
    try:
        return ensure_plan_list(candidate), None
    except RuntimeError as exc:
        return fallback, str(exc)


def enrich_plan_with_user_context(plan: list[dict[str, Any]], user_context: dict[str, Any]) -> list[dict[str, Any]]:
    enriched = []
    for step in plan:
        params = dict(step.get("params", {}))
        if step["action"] == "get_available_slots":
            if not params.get("date") and user_context.get("date"):
                params["date"] = user_context["date"]
            if not params.get("arena_id") and user_context.get("arena_id"):
                params["arena_id"] = user_context["arena_id"]
        enriched.append({"action": step["action"], "params": params})
    return enriched


def planner_agent(
    user_input: str,
    memory_context: list[dict[str, str]],
    user_context: dict[str, Any],
    trace_id: str,
) -> list[dict[str, Any]]:
    system = load_system_prompt("planner")

    skill = load_skill("planner")
    prompt = (
        f"{skill}\n\n"
        f"Контекст памяти:\n{json.dumps(memory_context, ensure_ascii=False, indent=2)}\n\n"
        f"Извлеченные параметры запроса:\n{json.dumps(user_context, ensure_ascii=False, indent=2)}\n\n"
        f"Запрос пользователя:\n{user_input}"
    )
    raw = call_llm(prompt, system, expect_json=True, trace_id=trace_id, agent="planner")
    parsed = json.loads(extract_json_block(raw))
    planned = enrich_plan_with_user_context(ensure_plan_list(parsed), user_context)
    return apply_planner_fallback(planned, user_context)


def knowledge_agent(user_input: str, memory_context: list[dict[str, str]], trace_id: str) -> dict[str, Any]:
    system = load_system_prompt("knowledge")

    skill = load_skill("knowledge")
    prompt = (
        f"{skill}\n\n"
        f"Фрагменты памяти:\n{json.dumps(memory_context, ensure_ascii=False, indent=2)}\n\n"
        f"Запрос пользователя:\n{user_input}\n\n"
        "Верни JSON вида {\"facts\": [...], \"missing_info\": [...]}."
    )
    raw = call_llm(prompt, system, expect_json=True, trace_id=trace_id, agent="knowledge")
    parsed = json.loads(extract_json_block(raw))
    parsed.setdefault("facts", [])
    parsed.setdefault("missing_info", [])
    return parsed


def reviewer_agent(
    user_input: str,
    plan: list[dict[str, Any]],
    knowledge_result: dict[str, Any],
    user_context: dict[str, Any],
    trace_id: str,
) -> dict[str, Any]:
    system = load_system_prompt("reviewer")

    skill = load_skill("reviewer")
    prompt = (
        f"{skill}\n\n"
        f"Запрос пользователя:\n{user_input}\n\n"
        f"План:\n{json.dumps(plan, ensure_ascii=False, indent=2)}\n\n"
        f"Факты:\n{json.dumps(knowledge_result, ensure_ascii=False, indent=2)}\n\n"
        f"Разрешенные действия:\n{json.dumps(sorted(ALLOWED_ACTIONS), ensure_ascii=False)}\n\n"
        "Верни JSON вида "
        "{\"approved\": true|false, \"issues\": [], \"final_plan\": [...]}."
    )
    raw = call_llm(prompt, system, expect_json=True, trace_id=trace_id, agent="reviewer")
    parsed = json.loads(extract_json_block(raw))
    parsed.setdefault("approved", False)
    parsed.setdefault("issues", [])
    parsed.setdefault("final_plan", plan)

    normalized_plan, normalization_issue = normalize_plan_or_fallback(parsed["final_plan"], plan)
    parsed["final_plan"] = apply_planner_fallback(normalized_plan, user_context)
    if normalization_issue:
        parsed["issues"].append(
            f"Reviewer вернул невалидный final_plan, использован исходный план Planner: {normalization_issue}"
        )

    return parsed


def build_headers(extra_headers: dict[str, str] | None = None) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    return headers


def api_request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    response_format: str = "json",
    trace_id: str | None = None,
) -> Any:
    url = f"{API_BASE_URL.rstrip('/')}{path}"
    record_metric("api_requests_total")
    log_event("api_request", trace_id=trace_id, agent="executor", method=method, url=url, params=params or {})

    try:
        with trace_span("api.request", trace_id=trace_id, method=method, path=path):
            response = requests.request(
                method=method,
                url=url,
                headers=build_headers(extra_headers),
                params=params,
                json=json_body,
                timeout=30,
            )
            response.raise_for_status()
    except requests.exceptions.RequestException as exc:
        raise RuntimeError(f"Ошибка при вызове API {url}: {exc}") from exc

    if response.status_code == 204 or not response.text.strip():
        return None
    if response_format == "text":
        return response.text
    return response.json()


def get_auth_header(trace_id: str) -> dict[str, str]:
    if BOOKING_AUTH_TOKEN:
        return {"Authorization": f"Bearer {BOOKING_AUTH_TOKEN}"}

    if not AGENT_USER_EMAIL or not AGENT_USER_PASSWORD:
        raise RuntimeError(
            "Для бронирования нужен BOOKING_AUTH_TOKEN или AGENT_USER_EMAIL/AGENT_USER_PASSWORD."
        )

    token = api_request(
        "POST",
        "/api/users/login",
        json_body={"email": AGENT_USER_EMAIL, "password": AGENT_USER_PASSWORD},
        response_format="text",
        trace_id=trace_id,
    )
    return {"Authorization": f"Bearer {token}"}


def require_fields(params: dict[str, Any], fields: list[str]) -> list[str]:
    return [field for field in fields if params.get(field) in (None, "", [])]


def execute_plan(plan: list[dict[str, Any]], trace_id: str) -> list[dict[str, Any]]:
    load_skill("executor")
    load_system_prompt("executor")
    execution_results: list[dict[str, Any]] = []
    known_arenas: list[dict[str, Any]] | None = None

    for step in plan:
        action = step["action"]
        params = dict(step.get("params", {}))

        try:
            if action == "get_list_of_arenas":
                data = api_request("GET", "/api/arenas", trace_id=trace_id)
                known_arenas = data
                execution_results.append({"action": action, "status": "ok", "data": data})
            elif action == "get_available_arenas":
                missing = require_fields(params, ["date"])
                if missing:
                    execution_results.append(
                        {
                            "action": action,
                            "status": "needs_input",
                            "missing_fields": missing,
                            "message": "Для получения доступных арен нужна date.",
                        }
                    )
                    continue

                if known_arenas is None:
                    known_arenas = api_request("GET", "/api/arenas", trace_id=trace_id)

                available_arenas = []
                for arena in known_arenas:
                    available_dates = api_request(
                        "GET",
                        f"/api/arenas/{arena['id']}/available-slot-dates",
                        trace_id=trace_id,
                    )
                    normalized_dates = {str(item) for item in (available_dates or [])}
                    if params["date"] in normalized_dates:
                        available_arenas.append(arena)

                execution_results.append({"action": action, "status": "ok", "data": available_arenas})
            elif action == "get_arena_details":
                missing = require_fields(params, ["arena_id"])
                if missing:
                    execution_results.append(
                        {
                            "action": action,
                            "status": "needs_input",
                            "missing_fields": missing,
                            "message": "Нужен идентификатор арены.",
                        }
                    )
                    continue

                if known_arenas is None:
                    known_arenas = api_request("GET", "/api/arenas", trace_id=trace_id)

                arena = next(
                    (item for item in known_arenas if item.get("id") == params["arena_id"]),
                    None,
                )
                execution_results.append({"action": action, "status": "ok", "data": arena})
            elif action == "get_available_slots":
                missing = require_fields(params, ["arena_id", "date"])
                if missing:
                    execution_results.append(
                        {
                            "action": action,
                            "status": "needs_input",
                            "missing_fields": missing,
                            "message": "Для получения слотов нужны arena_id и date.",
                        }
                    )
                    continue

                raw_slots = api_request(
                    "GET",
                    f"/api/arenas/{params['arena_id']}/slots",
                    params={"date": params["date"]},
                    trace_id=trace_id,
                )
                available_slots = [slot for slot in raw_slots if slot.get("status") == "AVAILABLE"]
                execution_results.append({"action": action, "status": "ok", "data": available_slots})
            elif action == "create_booking":
                record_metric("booking_create_attempts_total")
                missing = require_fields(params, ["arena_id", "date", "start_time"])
                if missing:
                    execution_results.append(
                        {
                            "action": action,
                            "status": "needs_input",
                            "missing_fields": missing,
                            "message": "Для создания брони нужны arena_id, date и start_time.",
                        }
                    )
                    continue

                slot_count = int(params.get("slot_count") or 1)
                raw_slots = api_request(
                    "GET",
                    f"/api/arenas/{params['arena_id']}/slots",
                    params={"date": params["date"]},
                    trace_id=trace_id,
                )
                if not has_consecutive_available_slots(raw_slots, params["start_time"], slot_count):
                    execution_results.append(
                        {
                            "action": action,
                            "status": "needs_input",
                            "message": "Выбранное время недоступно. Сначала выберите свободный последовательный слот.",
                        }
                    )
                    record_metric("request_missing_information_total")
                    continue

                data = api_request(
                    "POST",
                    "/api/bookings",
                    json_body={
                        "arenaId": int(params["arena_id"]),
                        "date": params["date"],
                        "startTime": params["start_time"],
                        "slotCount": slot_count,
                    },
                    extra_headers=get_auth_header(trace_id),
                    trace_id=trace_id,
                )
                record_metric("booking_create_success_total")
                execution_results.append({"action": action, "status": "ok", "data": data})
            elif action == "get_my_bookings":
                data = api_request(
                    "GET",
                    "/api/bookings/me",
                    extra_headers=get_auth_header(trace_id),
                    trace_id=trace_id,
                )
                execution_results.append({"action": action, "status": "ok", "data": data})
            elif action == "cancel_booking":
                missing = require_fields(params, ["booking_id"])
                if missing:
                    execution_results.append(
                        {
                            "action": action,
                            "status": "needs_input",
                            "missing_fields": missing,
                            "message": "Для отмены брони нужен booking_id.",
                        }
                    )
                    continue

                data = api_request(
                    "PATCH",
                    f"/api/bookings/{params['booking_id']}/cancel",
                    extra_headers=get_auth_header(trace_id),
                    trace_id=trace_id,
                )
                record_metric("booking_cancel_success_total")
                execution_results.append({"action": action, "status": "ok", "data": data})
            elif action == "request_missing_information":
                execution_results.append(
                    {
                        "action": action,
                        "status": "needs_input",
                        "message": params.get("question", "Нужно уточнение от пользователя."),
                    }
                )
                record_metric("request_missing_information_total")
            else:
                execution_results.append(
                    {
                        "action": action,
                        "status": "error",
                        "message": "Неизвестное действие executor.",
                    }
                )
        except RuntimeError as exc:
            execution_results.append({"action": action, "status": "error", "message": str(exc)})

    return execution_results


def has_consecutive_available_slots(slots: list[dict[str, Any]], start_time: str, slot_count: int) -> bool:
    available = {
        str(slot.get("startTime")): str(slot.get("endTime"))
        for slot in slots
        if slot.get("status") == "AVAILABLE"
    }
    current = start_time
    for _ in range(slot_count):
        next_time = available.get(current)
        if not next_time:
            return False
        current = next_time
    return True


def format_human_output(result: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append(f"Запрос: {result['user_input']}")

    issues = result.get("review", {}).get("issues", [])
    if issues:
        lines.append("")
        lines.append("Замечания review:")
        for issue in issues:
            lines.append(f"- {issue}")

    lines.append("")
    lines.append("План:")
    for index, step in enumerate(result.get("plan", []), start=1):
        lines.append(f"{index}. {step['action']} {json.dumps(step.get('params', {}), ensure_ascii=False)}")

    lines.append("")
    lines.append("Результат выполнения:")

    execution = result.get("execution", [])
    if not execution:
        lines.append("- Ничего не выполнено.")
        return "\n".join(lines)

    for step in execution:
        action = step.get("action")
        status = step.get("status")

        if status == "needs_input":
            lines.append(f"- {action}: нужно уточнение. {step.get('message', '')}")
            continue

        if status == "error":
            lines.append(f"- {action}: ошибка. {step.get('message', '')}")
            continue

        data = step.get("data")
        if action == "get_list_of_arenas" and isinstance(data, list):
            lines.append(f"- Найдено арен: {len(data)}")
            for arena in data[:5]:
                name = arena.get("name", "Без названия")
                address = arena.get("address", "Адрес не указан")
                lines.append(f"  {arena.get('id')}. {name} — {address}")
        elif action == "get_available_arenas" and isinstance(data, list):
            lines.append(f"- Доступных арен: {len(data)}")
            for arena in data:
                name = arena.get("name", "Без названия")
                address = arena.get("address", "Адрес не указан")
                lines.append(f"  {arena.get('id')}. {name} — {address}")
        elif action == "get_arena_details":
            if data:
                lines.append(
                    f"- Арена {data.get('id')}: {data.get('name', 'Без названия')} — {data.get('address', 'Адрес не указан')}"
                )
            else:
                lines.append("- Арена не найдена.")
        elif action == "get_available_slots" and isinstance(data, list):
            lines.append(f"- Доступных слотов: {len(data)}")
            for slot in data:
                lines.append(
                    f"  {slot.get('startTime', '?')} - {slot.get('endTime', '?')} ({slot.get('status', 'UNKNOWN')})"
                )
        elif action == "create_booking" and isinstance(data, dict):
            lines.append(
                f"- Бронь создана: #{data.get('id')} для арены {data.get('arenaId')} "
                f"на {data.get('bookingDate')} с {data.get('startTime')} до {data.get('endTime')}."
            )
        elif action == "get_my_bookings" and isinstance(data, list):
            lines.append(f"- Найдено броней: {len(data)}")
            for booking in data:
                lines.append(
                    f"  #{booking.get('id')}: арена {booking.get('arenaId')}, "
                    f"{booking.get('bookingDate')} {booking.get('startTime')}-{booking.get('endTime')}, "
                    f"статус {booking.get('status')}"
                )
        elif action == "cancel_booking" and isinstance(data, dict):
            lines.append(
                f"- Бронь #{data.get('id')} отменена. Текущий статус: {data.get('status')}."
            )
        else:
            lines.append(f"- {action}: выполнено.")

    return "\n".join(lines)


def run_system(user_input: str) -> dict[str, Any]:
    trace_id = str(uuid.uuid4())
    record_metric("system_runs_total")
    started_at = time.perf_counter()
    with trace_span("agent.run", trace_id=trace_id):
        log_event("system_start", trace_id=trace_id, user_input=user_input)
        with trace_span("memory.retrieve", trace_id=trace_id):
            memory_context, memory_metadata = retrieve_memory(user_input)
        user_context = parse_user_context(user_input)
        log_event(
            "memory_selected",
            trace_id=trace_id,
            files=[item["file"] for item in memory_context],
            memory_backend=memory_metadata["used_backend"],
            fallback_reason=memory_metadata["fallback_reason"],
        )

        knowledge_started = time.perf_counter()
        with trace_span("agent.knowledge", trace_id=trace_id):
            knowledge_result = knowledge_agent(user_input, memory_context, trace_id)
        knowledge_duration_ms = round((time.perf_counter() - knowledge_started) * 1000, 2)

        deterministic_plan = build_deterministic_plan(user_context)
        if deterministic_plan is not None:
            routing_mode = "deterministic"
            plan = deterministic_plan
            planner_duration_ms = 0.0
            review = {
                "approved": True,
                "issues": ["Использован детерминированный план для типового запроса."],
                "final_plan": deterministic_plan,
            }
            reviewer_duration_ms = 0.0
        else:
            routing_mode = "llm_pipeline"
            planner_started = time.perf_counter()
            with trace_span("agent.planner", trace_id=trace_id):
                plan = planner_agent(user_input, memory_context, user_context, trace_id)
            planner_duration_ms = round((time.perf_counter() - planner_started) * 1000, 2)

            reviewer_started = time.perf_counter()
            with trace_span("agent.reviewer", trace_id=trace_id):
                review = reviewer_agent(user_input, plan, knowledge_result, user_context, trace_id)
            reviewer_duration_ms = round((time.perf_counter() - reviewer_started) * 1000, 2)

        executor_started = time.perf_counter()
        with trace_span("agent.executor", trace_id=trace_id):
            execution = execute_plan(review["final_plan"], trace_id)
        executor_duration_ms = round((time.perf_counter() - executor_started) * 1000, 2)

    total_duration_ms = round((time.perf_counter() - started_at) * 1000, 2)

    if any(step.get("status") == "error" for step in execution):
        record_metric("system_errors_total")

    set_metric("last_run_total_duration_ms", total_duration_ms)
    set_metric("last_run_knowledge_duration_ms", knowledge_duration_ms)
    set_metric("last_run_planner_duration_ms", planner_duration_ms)
    set_metric("last_run_reviewer_duration_ms", reviewer_duration_ms)
    set_metric("last_run_executor_duration_ms", executor_duration_ms)

    timings_ms = {
        "knowledge": knowledge_duration_ms,
        "planner": planner_duration_ms,
        "reviewer": reviewer_duration_ms,
        "executor": executor_duration_ms,
        "total": total_duration_ms,
    }
    alerts = build_alerts(timings_ms, execution)
    set_metric("last_run_alerts_total", len(alerts))

    result = {
        "trace_id": trace_id,
        "user_input": user_input,
        "parsed_context": user_context,
        "knowledge": knowledge_result,
        "plan": review["final_plan"],
        "review": {
            "approved": review["approved"],
            "issues": review["issues"],
        },
        "execution": execution,
        "observability": {
            "trace_id": trace_id,
            "model": OLLAMA_MODEL,
            "api_base_url": API_BASE_URL,
            "memory_files": [item["file"] for item in memory_context],
            "memory": memory_metadata,
            "agent_count": 4,
            "agents": ["knowledge", "planner", "reviewer", "executor"],
            "mode": "read_only",
            "routing_mode": routing_mode,
            "timings_ms": timings_ms,
            "metrics_snapshot": dict(METRICS),
            "alerts": alerts,
        },
    }
    log_event(
        "system_done",
        trace_id=trace_id,
        approved=review["approved"],
        steps=len(result["plan"]),
        routing_mode=routing_mode,
        alerts=len(alerts),
    )
    return result


def build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Минимальная мультиагентная система для поиска арен и слотов")
    parser.add_argument("--input", dest="user_input", help="Запрос пользователя")
    parser.add_argument("--interactive", action="store_true", help="Запустить постоянный интерактивный режим")
    parser.add_argument("--metrics-port", type=int, default=METRICS_PORT, help="Порт HTTP endpoint /metrics")
    parser.add_argument("--pretty", action="store_true", help="Печатать результат в красивом формате")
    parser.add_argument("--quiet", action="store_true", help="Скрыть служебные JSON-логи")
    parser.add_argument("--human", action="store_true", help="Печатать человекочитаемый результат")
    return parser


def print_result(result: dict[str, Any], *, human: bool, pretty: bool) -> None:
    if human:
        print(format_human_output(result))
    elif pretty:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False))


def interactive_loop(*, human: bool, pretty: bool) -> None:
    print("Интерактивный режим агента. Для выхода введи: exit, quit или выход")
    while True:
        try:
            user_input = input("\nВведите запрос: ").strip()
        except EOFError:
            break

        if user_input.lower() in {"exit", "quit", "выход"}:
            break
        if not user_input:
            print("Пустой запрос пропущен.")
            continue

        try:
            result = run_system(user_input)
            print_result(result, human=human, pretty=pretty)
        except Exception as exc:
            record_metric("system_errors_total")
            log_event("system_error", message=str(exc))
            print(f"Ошибка: {exc}")


def main() -> None:
    global LOG_ENABLED

    parser = build_cli()
    args = parser.parse_args()
    LOG_ENABLED = not args.quiet
    init_tracing()

    metrics_server = None
    if args.interactive:
        metrics_server = start_metrics_server(args.metrics_port)

    try:
        if args.interactive:
            interactive_loop(human=args.human, pretty=args.pretty)
            return

        user_input = args.user_input or input("Введите запрос: ").strip()
        if not user_input:
            raise SystemExit("Пустой запрос.")

        result = run_system(user_input)
        print_result(result, human=args.human, pretty=args.pretty)
    finally:
        if metrics_server is not None:
            metrics_server.shutdown()


if __name__ == "__main__":
    main()
