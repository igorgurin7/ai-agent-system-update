import argparse
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import planner


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CASES_PATH = BASE_DIR / "evals" / "test_cases.json"
DEFAULT_LLM_CASES_PATH = BASE_DIR / "evals" / "llm_cases.json"
DEFAULT_RESULTS_DIR = BASE_DIR / "evals" / "results"


def load_cases(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


def extract_actions(result: dict[str, Any]) -> list[str]:
    return [step.get("action", "") for step in result.get("plan", [])]


def compare_actions(expected: list[str], actual: list[str]) -> dict[str, Any]:
    expected_set = set(expected)
    actual_set = set(actual)
    return {
        "all_expected_present": expected_set.issubset(actual_set),
        "missing_actions": sorted(expected_set - actual_set),
        "unexpected_actions": sorted(actual_set - expected_set),
    }


def has_invalid_actions(actions: list[str]) -> bool:
    return any(action not in planner.ALLOWED_ACTIONS for action in actions)


def run_planner_case(case: dict[str, Any]) -> dict[str, Any]:
    user_input = case["input"]
    started_at = datetime.now(timezone.utc)
    memory_context, memory_metadata = planner.retrieve_memory(user_input)
    user_context = planner.parse_user_context(user_input)
    deterministic_plan = planner.build_deterministic_plan(user_context)
    routing_mode = "deterministic" if deterministic_plan is not None else "llm_pipeline"
    error = None

    try:
        if deterministic_plan is not None:
            plan = deterministic_plan
        else:
            plan = planner.planner_agent(
                user_input,
                memory_context,
                user_context,
                trace_id=f"eval-planner-{started_at.timestamp()}",
            )
    except Exception as exc:
        plan = []
        error = str(exc)

    actual_actions = [step.get("action", "") for step in plan]
    comparison = compare_actions(case.get("expected_actions", []), actual_actions)
    success = error is None and comparison["all_expected_present"] and not has_invalid_actions(actual_actions)

    return {
        "id": case.get("id"),
        "category": case.get("category", "uncategorized"),
        "level": "planner",
        "input": user_input,
        "expected_actions": case.get("expected_actions", []),
        "actual_actions": actual_actions,
        "success": success,
        "comparison": comparison,
        "invalid_action": has_invalid_actions(actual_actions),
        "json_or_planning_error": error,
        "routing_mode": routing_mode,
        "memory": memory_metadata,
        "expected_missing_fields": case.get("expected_missing_fields", []),
        "actual_missing_fields": extract_missing_fields(plan),
        "latency_ms": round((datetime.now(timezone.utc) - started_at).total_seconds() * 1000, 2),
    }


def run_llm_case(case: dict[str, Any]) -> dict[str, Any]:
    started_at = datetime.now(timezone.utc)
    raw_response = ""
    parsed_json = None
    error = None

    try:
        raw_response = planner.call_llm(
            case["prompt"],
            case.get("system", "Верни только JSON."),
            expect_json=case.get("expect_json", False),
            trace_id=f"eval-llm-{case.get('id', started_at.timestamp())}",
            agent="llm_eval",
        )
        if case.get("expect_json", False):
            parsed_json = json.loads(planner.extract_json_block(raw_response))
    except Exception as exc:
        error = str(exc)

    required_keys = case.get("required_keys", [])
    expected_substrings = case.get("expected_substrings", [])
    forbidden_substrings = case.get("forbidden_substrings", [])
    haystack = raw_response.lower()

    missing_keys = []
    if isinstance(parsed_json, dict):
        missing_keys = [key for key in required_keys if key not in parsed_json]
    elif required_keys:
        missing_keys = required_keys

    missing_expected = [
        item for item in expected_substrings
        if item.lower() not in haystack
    ]
    found_forbidden = [
        item for item in forbidden_substrings
        if item.lower() in haystack
    ]

    success = error is None and not missing_keys and not missing_expected and not found_forbidden
    return {
        "id": case.get("id"),
        "category": case.get("category", "uncategorized"),
        "level": "llm",
        "success": success,
        "error": error,
        "raw_response": raw_response,
        "parsed_json": parsed_json,
        "missing_keys": missing_keys,
        "missing_expected_substrings": missing_expected,
        "found_forbidden_substrings": found_forbidden,
        "latency_ms": round((datetime.now(timezone.utc) - started_at).total_seconds() * 1000, 2),
    }


def extract_missing_fields(plan: list[dict[str, Any]]) -> list[str]:
    fields: list[str] = []
    for step in plan:
        params = step.get("params", {})
        if isinstance(params, dict):
            raw_fields = params.get("missing_fields", [])
            if isinstance(raw_fields, list):
                fields.extend(str(field) for field in raw_fields)
    return sorted(set(fields))


def run_system_case(case: dict[str, Any]) -> dict[str, Any]:
    user_input = case["input"]
    result = planner.run_system(user_input)
    actual_actions = extract_actions(result)
    comparison = compare_actions(case.get("expected_actions", []), actual_actions)
    executor_errors = [step for step in result.get("execution", []) if step.get("status") == "error"]
    needs_input = [step for step in result.get("execution", []) if step.get("status") == "needs_input"]
    success = comparison["all_expected_present"] and not executor_errors and not has_invalid_actions(actual_actions)

    return {
        "id": case.get("id"),
        "category": case.get("category", "uncategorized"),
        "level": "system",
        "input": user_input,
        "expected_actions": case.get("expected_actions", []),
        "actual_actions": actual_actions,
        "success": success,
        "comparison": comparison,
        "invalid_action": has_invalid_actions(actual_actions),
        "executor_error_count": len(executor_errors),
        "needs_input_count": len(needs_input),
        "timings_ms": result.get("observability", {}).get("timings_ms", {}),
        "routing_mode": result.get("observability", {}).get("routing_mode"),
        "trace_id": result.get("trace_id"),
        "memory": result.get("observability", {}).get("memory", {}),
        "alerts": result.get("observability", {}).get("alerts", []),
        "review_issues": result.get("review", {}).get("issues", []),
        "execution_statuses": [
            {"action": step.get("action"), "status": step.get("status")}
            for step in result.get("execution", [])
        ],
    }


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    passed = sum(1 for result in results if result["success"])
    failed = total - passed
    action_accuracy = round(passed / total, 4) if total else 0.0
    average_total_ms = 0.0
    deterministic_cases = sum(1 for result in results if result.get("routing_mode") == "deterministic")
    llm_pipeline_cases = sum(1 for result in results if result.get("routing_mode") == "llm_pipeline")
    executor_error_count = sum(result.get("executor_error_count", 0) for result in results)
    needs_input_count = sum(result.get("needs_input_count", 0) for result in results)
    alert_count = sum(len(result.get("alerts", [])) for result in results)
    invalid_action_count = sum(1 for result in results if result.get("invalid_action"))
    planning_error_count = sum(1 for result in results if result.get("json_or_planning_error"))
    llm_error_count = sum(1 for result in results if result.get("level") == "llm" and result.get("error"))
    totals = [
        result.get("timings_ms", {}).get("total")
        for result in results
        if isinstance(result.get("timings_ms", {}).get("total"), (int, float))
    ]
    if totals:
        average_total_ms = round(sum(totals) / len(totals), 2)

    latency_values = [
        result.get("latency_ms")
        for result in results
        if isinstance(result.get("latency_ms"), (int, float))
    ]
    if latency_values and not totals:
        average_total_ms = round(sum(latency_values) / len(latency_values), 2)

    return {
        "total_cases": total,
        "passed_cases": passed,
        "failed_cases": failed,
        "success_rate": action_accuracy,
        "action_accuracy": action_accuracy,
        "average_total_ms": average_total_ms,
        "p50_latency_ms": percentile(totals or latency_values, 50),
        "p95_latency_ms": percentile(totals or latency_values, 95),
        "deterministic_cases": deterministic_cases,
        "llm_pipeline_cases": llm_pipeline_cases,
        "executor_error_count": executor_error_count,
        "needs_input_count": needs_input_count,
        "alert_count": alert_count,
        "invalid_action_count": invalid_action_count,
        "planning_error_count": planning_error_count,
        "llm_error_count": llm_error_count,
        "by_category": summarize_by_category(results),
    }


def percentile(values: list[float], percentile_value: int) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return round(values[0], 2)
    sorted_values = sorted(values)
    index = round((percentile_value / 100) * (len(sorted_values) - 1))
    return round(sorted_values[index], 2)


def summarize_by_category(results: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for result in results:
        grouped.setdefault(result.get("category", "uncategorized"), []).append(result)

    summary = {}
    for category, category_results in grouped.items():
        total = len(category_results)
        passed = sum(1 for result in category_results if result["success"])
        latencies = [
            result.get("timings_ms", {}).get("total", result.get("latency_ms"))
            for result in category_results
        ]
        numeric_latencies = [value for value in latencies if isinstance(value, (int, float))]
        summary[category] = {
            "total": total,
            "passed": passed,
            "accuracy": round(passed / total, 4) if total else 0.0,
            "average_latency_ms": round(statistics.mean(numeric_latencies), 2) if numeric_latencies else None,
        }
    return summary


def save_results(results_dir: Path, payload: dict[str, Any], level: str) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output_path = results_dir / f"eval-results-{level}-{timestamp}.json"
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return output_path


def build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Запуск evals для мультиагентной системы")
    parser.add_argument("--cases", help="Путь к JSON с тест-кейсами")
    parser.add_argument(
        "--level",
        choices=["llm", "planner", "system"],
        default="planner",
        help="llm проверяет модель, planner проверяет выбор действий без API, system прогоняет систему целиком",
    )
    parser.add_argument("--quiet", action="store_true", help="Скрыть служебные логи planner.py")
    return parser


def main() -> None:
    args = build_cli().parse_args()
    planner.LOG_ENABLED = not args.quiet

    if args.cases:
        cases_path = Path(args.cases)
    elif args.level == "llm":
        cases_path = DEFAULT_LLM_CASES_PATH
    else:
        cases_path = DEFAULT_CASES_PATH

    cases = load_cases(cases_path)
    if args.level == "llm":
        case_results = [run_llm_case(case) for case in cases]
    elif args.level == "planner":
        case_results = [run_planner_case(case) for case in cases]
    else:
        case_results = [run_system_case(case) for case in cases]
    summary = summarize(case_results)

    payload = {
        "cases_file": str(cases_path),
        "level": args.level,
        "summary": summary,
        "results": case_results,
    }
    output_path = save_results(DEFAULT_RESULTS_DIR, payload, args.level)

    print("Результаты evals:")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Подробный файл: {output_path}")


if __name__ == "__main__":
    main()
