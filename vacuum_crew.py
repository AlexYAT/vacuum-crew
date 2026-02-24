"""
Точка входа: приём user_query (пока хардкод), формирование запроса под MARKET,
запуск run_pipeline, вывод моделей/coverage/источников и отчёта observability.
"""
import argparse
import json
from collections import Counter
from datetime import datetime, timezone
import logging
from pathlib import Path
from urllib.parse import urlparse

from config import sanitize_url, setup_logging, settings
from agents import run_pipeline, run_second_pass_only
from schemas import SourceTier, VacuumModel

# Дефолт запроса, если не передан в CLI
DEFAULT_USER_QUERY = "робот пылесос"

RESULTS_DIR = Path(settings.RESULTS_DIR)
RESULTS_JSON = RESULTS_DIR / "results.json"
PROGRESS_LOG = RESULTS_DIR / "progress.log"

log = logging.getLogger(__name__)


def _build_query(user_query: str) -> str:
    """Собирает итоговый запрос: user_query + ключевые слова RU + MARKET_CITY + Россия."""
    base = (user_query or "").strip() or DEFAULT_USER_QUERY
    market = (getattr(settings, "MARKET", "RU") or "RU").upper()
    city = (getattr(settings, "MARKET_CITY", "") or "").strip()
    if market == "RU":
        parts = [base, "робот-пылесос", "станция самоочистки", "влажная уборка", "лидар"]
        if city:
            parts.append(city)
        parts.append("Россия")
        return " ".join(parts)
    return f"{base} {market}".strip()


def main() -> None:
    """Запуск пайплайна: запрос + MARKET, run_pipeline, вывод, сохранение JSON и лог."""
    setup_logging()
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(PROGRESS_LOG, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logging.getLogger().addHandler(fh)

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "query",
        nargs="?",
        default=DEFAULT_USER_QUERY,
        help="Поисковый запрос (например: робот пылесос до 60000 руб)",
    )
    parser.add_argument("--second-pass-only", action="store_true", help="Только second-pass: загрузить candidates из results.json")
    args = parser.parse_args()

    USER_QUERY = (args.query or "").strip() or DEFAULT_USER_QUERY
    query = _build_query(USER_QUERY)

    if args.second_pass_only:
        if not RESULTS_JSON.exists():
            log.error("results.json не найден. Сначала запустите полный пайплайн.")
            return
        with open(RESULTS_JSON, encoding="utf-8") as f:
            data = json.load(f)
        candidates_data = data.get("candidates", data) if isinstance(data, dict) else data
        if isinstance(candidates_data, list):
            candidates = [VacuumModel.model_validate(c) for c in candidates_data]
        else:
            log.error("В results.json нет candidates.")
            return
        log.info("Second-pass only: загружено %s кандидатов из %s", len(candidates), RESULTS_JSON)
        top_3, candidates, report = run_second_pass_only(candidates, USER_QUERY)
    else:
        top_3, candidates, report = run_pipeline(USER_QUERY)

    log.info(
        "Config: BRAVE_API_KEY=%s, OPENAI_API_KEY=%s, MARKET=%s, MARKET_CITY=%s, PREFERRED_CURRENCY=%s",
        "set" if (settings.BRAVE_API_KEY and settings.BRAVE_API_KEY.strip()) else "missing",
        "set" if (settings.OPENAI_API_KEY and settings.OPENAI_API_KEY.strip()) else "missing",
        getattr(settings, "MARKET", "RU"),
        getattr(settings, "MARKET_CITY", ""),
        getattr(settings, "PREFERRED_CURRENCY", "RUB"),
    )
    log.info("Starting pipeline with query=%s", query)
    log.info(
        "%s: %s candidates, top_3=%s",
        "Second-pass finished" if args.second_pass_only else "Pipeline finished",
        len(candidates),
        len(top_3),
    )

    # 1) TOP-3 с объяснением
    print("\n--- TOP-3 (по score) ---")
    for i, m in enumerate(top_3, 1):
        sc = (m.raw_data or {}).get("score", 0.0)
        cov = m.coverage if m.coverage is not None else 0.0
        reasons = []
        if m.self_empty is True:
            reasons.append("self_empty")
        if m.mop is True:
            reasons.append("mop")
        if m.navigation_type and str(m.navigation_type).lower() == "lidar":
            reasons.append("lidar")
        if m.price is not None and m.price <= 60000:
            reasons.append("price<=60k")
        reasons.append(f"coverage={cov:.2f}")
        warns = []
        if m.brand is None:
            warns.append("brand=None")
        if m.price is not None and m.price < 5000:
            warns.append("проверь: возможно не робот-пылесос (price<5k)")
        warn_s = f" [WARN: {'; '.join(warns)}]" if warns else ""
        print(f"  {i}. {m.model} (brand={m.brand}) score={sc:.1f}{warn_s}")
        print(f"     Причины: {', '.join(reasons)}")

    # 2) Markdown table
    print("\n--- Сравнение кандидатов ---")
    print("| model | price | navigation | battery | mop | self_empty | coverage | sources |")
    print("|-------|-------|------------|---------|-----|------------|----------|---------|")
    for m in candidates[:12]:
        price_s = str(int(m.price)) if m.price is not None else "-"
        nav = (m.navigation_type or "-")[:10]
        bat = str(m.battery_minutes) if m.battery_minutes is not None else "-"
        mop_s = "да" if m.mop is True else "нет" if m.mop is False else "-"
        se_s = "да" if m.self_empty is True else "нет" if m.self_empty is False else "-"
        cov = f"{(m.coverage or 0):.2f}"
        n_src = len(m.source_urls or [])
        print(f"| {m.model[:25]} | {price_s} | {nav} | {bat} | {mop_s} | {se_s} | {cov} | {n_src} |")

    # 3) Источники (уникальные домены)
    all_urls = set()
    for m in candidates:
        all_urls.update(m.source_urls or [])
    domains = sorted({urlparse(u).netloc for u in all_urls if u})
    print("\n--- Источники (домены) ---")
    for d in domains[:20]:
        print(f"  {d}")

    # 4) Предупреждения (WARNING)
    top_blocked = report.get("top_blocked_domains", [])
    print("\n--- Предупреждения ---")
    if top_blocked:
        msg = f"  Блокируемые домены: {', '.join(top_blocked)}"
        log.warning(msg)
        print(msg)
    req_fields = ["price", "navigation_type", "battery_minutes", "mop", "self_empty"]
    missing_counts: dict[str, int] = {f: 0 for f in req_fields}
    for m in candidates:
        if m.price is None:
            missing_counts["price"] += 1
        if not (m.navigation_type and str(m.navigation_type).strip()):
            missing_counts["navigation_type"] += 1
        if m.battery_minutes is None:
            missing_counts["battery_minutes"] += 1
        if m.mop is None:
            missing_counts["mop"] += 1
        if m.self_empty is None:
            missing_counts["self_empty"] += 1
    sorted_missing = sorted(missing_counts.items(), key=lambda x: -x[1])
    if sorted_missing and sorted_missing[0][1] > 0:
        msg = f"  Чаще всего отсутствуют: {', '.join(f'{k}({v})' for k, v in sorted_missing)}"
        log.warning(msg)
        print(msg)

    def _sanitize_model_dump(d: dict) -> dict:
        out = dict(d)
        if "source_urls" in out and isinstance(out["source_urls"], list):
            out["source_urls"] = [sanitize_url(u) for u in out["source_urls"]]
        if "raw_data" in out and isinstance(out["raw_data"], dict):
            rd = dict(out["raw_data"])
            if "evidence" in rd and isinstance(rd["evidence"], dict):
                rd["evidence"] = {k: (v[:80] + "..." if isinstance(v, str) and len(v) > 80 else v) for k, v in rd["evidence"].items()}
            out["raw_data"] = rd
        return out

    out = {
        "run_metadata": {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "market": getattr(settings, "MARKET", "RU"),
            "market_city": getattr(settings, "MARKET_CITY", ""),
            "query": USER_QUERY,
        },
        "top_3": [_sanitize_model_dump(m.model_dump(mode="json")) for m in top_3],
        "candidates": [_sanitize_model_dump(m.model_dump(mode="json")) for m in candidates],
        "blocked_domains": report.get("top_blocked_domains", []),
        "fetch_status_counts": report.get("fetch_status_counts", {}),
        "report": {k: (dict(v) if isinstance(v, Counter) else v) for k, v in report.items()},
        "second_pass_picks": {k: [sanitize_url(u) for u in v] for k, v in report.get("second_pass_picks", {}).items()},
        "second_pass_queries": report.get("second_pass_queries", {}),
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    with open(RESULTS_JSON, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    log.info("Saved top_3=%s, candidates=%s to %s", len(top_3), len(candidates), RESULTS_JSON)


if __name__ == "__main__":
    main()
