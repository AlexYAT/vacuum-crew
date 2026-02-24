"""
Агенты пайплайна: SourceResearcher (поиск), Fetcher (загрузка), Extractor (извлечение),
Analyst (coverage), Validator (retry + stop). Sequential, observability: report + [SEARCH]/[URL] логи.
"""
import logging
from collections import Counter
from urllib.parse import urlparse

from bs4 import BeautifulSoup

import re

from config import sanitize_url, settings, RESULTS_PATH
from policy import calculate_coverage, calculate_score, should_retry, stop_condition
from schemas import CrawlResult, FetchStatus, SourceHit, SourceTier, VacuumModel
from tools.fetch import fetch_url
from tools.search import build_queries, search_sources
from tools.extract import BRANDS, collect_model_snippets, extract_vacuum_models, llm_extract_specs
from tools.search import search_spec_sources_for_model

log = logging.getLogger(__name__)

JUNK_WORDS = ("робот-пылесос", "робот пылесос", "robot vacuum", "robot vac")
VACUUM_CONTEXT_MARKERS = ("робот", "пылесос", "уборка", "влажн", "самоочист", "станц")
STRONG_MODEL_PATTERNS = [
    re.compile(r"\b(?:S|Q|X|J|L|R)\d+[\s\-]*(?:MaxV|Ultra|Pro|Revo|Omni|\+)?", re.I),
    re.compile(r"\b[A-Za-z]\d+\+?\b", re.I),
    re.compile(r"\b(?:L10s|X2\s+Omni|j7\+|i7\+)\b", re.I),
]
ANTI_PATTERNS = [
    (re.compile(r"\bVCR\b", re.I), "VCR_suspicious"),
    (re.compile(r"\bE0\b(?!\w)", re.I), "E0_standalone_suspicious"),
]


def _normalize_model_name(name: str) -> str:
    """
    Сильная очистка: нумерация, хвосты, стрелки, битая кодировка, обрезка до 80.
    """
    if not name:
        return ""
    before = name
    s = name
    s = s.replace("\ufffd", "")  # битая кодировка
    s = re.sub(r"^\s*\d+[\.\)]\s*", "", s)  # ведущая нумерация
    s = re.sub(r"\s*Узнать актуальные цены.*", "", s, flags=re.I)
    s = re.sub(r"\s*актуальные цены.*", "", s, flags=re.I)
    s = re.sub(r"\s*смотреть.*", "", s, flags=re.I)
    s = re.sub(r"\s*купить.*", "", s, flags=re.I)
    s = re.sub(r"\s*—\s*.*цены.*", "", s, flags=re.I)
    s = re.sub(r"[>»→]+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    for j in JUNK_WORDS:
        s = re.sub(re.escape(j), "", s, flags=re.IGNORECASE)
        s = re.sub(r"\s+", " ", s).strip()
    if len(s) > 80:
        pos = s[:80].rfind(" ")
        s = s[: pos if pos > 20 else 80].strip()
    s = s.strip()
    if before != s:
        log.debug('[NORMALIZE] before="%s" after="%s"', before[:60], s[:60])
    return s


def is_plausible_vacuum_model(model: VacuumModel, context_text: str | None) -> tuple[bool, str]:
    """
    Проверка, похож ли кандидат на робот-пылесос.
    Возвращает (ok, reason).
    """
    name = (model.model or "").strip()
    if len(name) < 4:
        return False, "name_too_short"
    lower = name.lower()
    has_brand = any(b.lower() in lower for b in BRANDS)
    has_model_pattern = any(p.search(name) for p in STRONG_MODEL_PATTERNS)
    if not has_brand and not has_model_pattern:
        return False, "no_brand_or_model_pattern"
    if context_text:
        ctx = context_text.lower()
        has_context = any(m in ctx for m in VACUUM_CONTEXT_MARKERS)
        if not has_context:
            return False, "no_vacuum_context_in_snippet"
    else:
        has_context = False
    for pat, reason in ANTI_PATTERNS:
        if pat.search(name) and not (has_brand and has_context):
            return False, reason
    return True, "ok"


def _evidence_guard(
    evidence: dict,
    field: str,
    model_name: str,
    brand: str | None,
    url: str,
) -> bool:
    """Проверяет, что evidence подтверждает контекст робота-пылесоса."""
    ev = evidence.get(field)
    if not ev or not isinstance(ev, str) or not ev.strip():
        return False
    ev_lower = ev.lower()
    model_in_ev = model_name.lower() in ev_lower if model_name else False
    brand_in_ev = brand and brand.lower() in ev_lower
    has_context = any(m in ev_lower for m in VACUUM_CONTEXT_MARKERS)
    if not (model_in_ev or brand_in_ev):
        log.debug('[ENRICH_GUARD] rejected field=%s model="%s" reason=no_model_or_brand url=%s', field, model_name[:40], sanitize_url(url))
        return False
    if not has_context:
        log.debug('[ENRICH_GUARD] rejected field=%s model="%s" reason=weak_evidence url=%s', field, model_name[:40], sanitize_url(url))
        return False
    return True


def _dedup_key(model: VacuumModel) -> str:
    return (model.model or "").strip().lower() + "|" + (model.brand or "")


def _merge_model_into(existing: VacuumModel, new: VacuumModel) -> None:
    """Слить source_urls и raw_data (evidence) из new в existing."""
    existing.source_urls = list(set((existing.source_urls or []) + (new.source_urls or [])))
    er = existing.raw_data or {}
    nr = new.raw_data or {}
    if nr.get("evidence"):
        er = dict(er)
        er["evidence"] = nr.get("evidence")
    if nr.get("specs_source"):
        er = dict(er)
        er["specs_source"] = nr["specs_source"]
    for k, v in nr.items():
        if k not in er and v is not None:
            er = dict(er)
            er[k] = v
    existing.raw_data = er


def _append_log(line: str) -> None:
    """INFO лог в progress.log и logger."""
    log.info("%s", line.replace("\n", " "))


def _run_second_pass(
    candidates: list[VacuumModel],
    report: dict,
    query: str,
) -> None:
    """
    Second-pass: поиск OEM/spec URL по каждой модели, fetch, enrich.
    Обновляет candidates in-place и report.
    """
    min_cand = getattr(settings, "MIN_CANDIDATES", 8)
    if len(candidates) < min(min_cand, 5):
        return
    budget = [getattr(settings, "MAX_LLM_CALLS_SECOND_PASS", 12)]
    _append_log(f"[SECOND_PASS] start candidates={len(candidates)} budget={budget[0]}")

    sp_fetch_counts: Counter = Counter()
    sp_blocked: Counter = Counter()
    models_touched = 0
    models_improved = 0
    pages_fetched_ok = 0
    specs_filled_total = 0

    to_enrich = sorted(candidates, key=lambda x: x.coverage or 0.0)
    for m in to_enrich:
        if budget[0] <= 0:
            break
        if (m.coverage or 0) >= 0.9:
            continue
        model_name = m.model or ""
        brand = m.brand
        cov_before = m.coverage or 0.0

        hits, queries_used = search_spec_sources_for_model(model_name, brand)
        report["second_pass_search_total_urls"] = report.get("second_pass_search_total_urls", 0) + len(hits)
        report["second_pass_queries"][model_name] = queries_used
        for q in queries_used[:2]:
            log.debug("[SECOND_PASS] query=%s", q[:80] if q else "")

        existing_urls = set(m.source_urls or [])
        picked = [h for h in hits if h.url not in existing_urls][:5]
        picked_urls = [h.url for h in picked]
        report["second_pass_picks"][model_name] = picked_urls
        report["second_pass_picked_urls_total"] = report.get("second_pass_picked_urls_total", 0) + len(picked_urls)

        tier_counts = report.get("second_pass_urls_by_tier", {})
        for h in picked:
            tier_counts[h.tier.value] = tier_counts.get(h.tier.value, 0) + 1
        report["second_pass_urls_by_tier"] = tier_counts

        log.debug(
            '[SECOND_PASS] model="%s" brand=%s cov_before=%.2f search_hits=%s picked=%s urls=%s',
            model_name, brand, cov_before, len(hits), len(picked), [sanitize_url(u) for u in picked_urls[:2]],
        )

        filled_this_model = 0
        for hit in picked:
            if budget[0] <= 0:
                break
            cr = fetch_url(hit.url)
            sp_fetch_counts[cr.status.value] = sp_fetch_counts.get(cr.status.value, 0) + 1
            try:
                domain = urlparse(cr.final_url or hit.url).netloc or "unknown"
                if cr.status in (FetchStatus.HTTP_403, FetchStatus.BLOCKED):
                    sp_blocked[domain] = sp_blocked.get(domain, 0) + 1
            except Exception:
                pass
            log.debug(
                "[SECOND_PASS_FETCH] status=%s http=%s url=%s domain=%s",
                cr.status.value, cr.http_status or "", sanitize_url(hit.url), urlparse(hit.url).netloc or "",
            )
            if cr.status != FetchStatus.OK:
                continue
            pages_fetched_ok += 1
            page_text = (
                BeautifulSoup(cr.content, "html.parser").get_text(separator=" ", strip=True)
                or cr.content
                or ""
            )
            snippets = collect_model_snippets(page_text, model_name)
            if not snippets:
                continue
            result = llm_extract_specs(snippets, model_name, hit.url, budget)
            if not result or not isinstance(result.get("evidence"), dict):
                continue
            evidence = result["evidence"]
            filled: list[str] = []
            for f in ["price", "navigation_type", "battery_minutes", "mop", "self_empty"]:
                if not _evidence_guard(evidence, f, model_name, brand, hit.url):
                    continue
                ev = evidence.get(f)
                if ev and isinstance(ev, str) and ev.strip():
                    val = result.get(f)
                    if f == "price" and val is not None:
                        m.price = float(val) if isinstance(val, (int, float)) else None
                        if result.get("currency"):
                            m.currency = str(result["currency"]).strip() or None
                        filled.append(f)
                    elif f == "navigation_type" and val is not None:
                        m.navigation_type = str(val).strip() or None
                        filled.append(f)
                    elif f == "battery_minutes" and val is not None:
                        m.battery_minutes = int(val) if isinstance(val, (int, float)) else None
                        filled.append(f)
                    elif f == "mop" and val is not None:
                        m.mop = val if isinstance(val, bool) else str(val).lower() in ("true", "1", "yes", "да")
                        filled.append(f)
                    elif f == "self_empty" and val is not None:
                        m.self_empty = val if isinstance(val, bool) else str(val).lower() in ("true", "1", "yes", "да")
                        filled.append(f)
            if filled:
                m.coverage = calculate_coverage(m)
                m.source_urls = list(set((m.source_urls or []) + [hit.url]))
                m.raw_data = dict(m.raw_data or {})
                m.raw_data["specs_source"] = "llm_snippets"
                m.raw_data["evidence"] = evidence
                filled_this_model += len(filled)
                specs_filled_total += len(filled)
                log.debug(
                    '[SECOND_PASS_EXTRACT] model="%s" filled=%s cov_after=%.2f url=%s',
                    model_name, filled, m.coverage or 0, sanitize_url(hit.url),
                )

        if filled_this_model > 0:
            models_touched += 1
            cov_after = m.coverage or 0.0
            if cov_after > cov_before:
                models_improved += 1

    report["second_pass_fetch_status_counts"] = dict(sp_fetch_counts)
    report["second_pass_models_touched"] = models_touched
    report["second_pass_models_improved"] = models_improved
    report["second_pass_top_domains"] = [d for d, _ in sp_blocked.most_common(5)]
    _append_log(
        f"[SECOND_PASS] done models_touched={models_touched} pages_fetched_ok={pages_fetched_ok} "
        f"specs_filled_total={specs_filled_total} models_improved={models_improved}"
    )


def run_second_pass_only(
    candidates: list[VacuumModel], query: str
) -> tuple[list[VacuumModel], list[VacuumModel], dict]:
    """
    Только second-pass: enrich кандидатов через поиск OEM/spec URL.
    Возвращает (top_3, candidates, report).
    """
    report: dict = {
        "second_pass_search_total_urls": 0,
        "second_pass_urls_by_tier": {},
        "second_pass_picked_urls_total": 0,
        "second_pass_fetch_status_counts": {},
        "second_pass_models_touched": 0,
        "second_pass_models_improved": 0,
        "second_pass_top_domains": [],
        "second_pass_picks": {},
        "second_pass_queries": {},
    }
    _run_second_pass(candidates, report, query)
    for m in candidates:
        m.coverage = calculate_coverage(m)
        m.raw_data = dict(m.raw_data or {})
        m.raw_data["score"] = calculate_score(m, query)
    sorted_candidates = sorted(
        candidates,
        key=lambda x: (-(x.raw_data or {}).get("score", 0.0), -(x.coverage or 0)),
    )
    top_3 = sorted_candidates[: settings.MAX_MODELS]
    return top_3, sorted_candidates, report


def run_pipeline(user_query: str) -> tuple[list[VacuumModel], list[VacuumModel], dict]:
    """
    Последовательно: поиск → загрузка URL → извлечение моделей.
    Возвращает (top_3, candidates, report).
    """
    query = (user_query or "").strip()
    if not query:
        return [], {}

    report: dict = {
        "sources_total": 0,
        "sources_by_tier": {},
        "fetch_ok_count": 0,
        "fetch_status_counts": Counter(),
        "js_required_count": 0,
        "extracted_models_count": 0,
        "per_url_extract_stats": {},
        "pages_ok": 0,
        "models_total": 0,
        "top_blocked_domains": [],
        "second_pass_search_total_urls": 0,
        "second_pass_urls_by_tier": {},
        "second_pass_picked_urls_total": 0,
        "second_pass_fetch_status_counts": Counter(),
        "second_pass_models_touched": 0,
        "second_pass_models_improved": 0,
        "second_pass_top_domains": [],
        "second_pass_picks": {},
        "second_pass_queries": {},
    }

    # SourceResearcher: build_queries + search_sources
    market = getattr(settings, "MARKET", "RU") or "RU"
    city = getattr(settings, "MARKET_CITY", "") or ""
    queries = build_queries(query, market, city)
    hits: list[SourceHit] = []
    seen_urls_search: set[str] = set()
    for q in queries:
        for h in search_sources(q, max_results=settings.MAX_SEARCH_RESULTS):
            if h.url not in seen_urls_search:
                hits.append(h)
                seen_urls_search.add(h.url)
        if len(hits) >= settings.MAX_SEARCH_RESULTS * 2:
            break

    if not hits:
        report["sources_total"] = 0
        _append_log("[SEARCH] sources_total=0")
        return [], [], report

    report["sources_total"] = len(hits)
    report["sources_by_tier"] = {k.value: v for k, v in Counter(h.tier for h in hits).items()}
    _append_log(f"[SEARCH] sources_total={len(hits)}")
    for h in hits[:10]:
        log.debug("[SEARCH_HIT] tier=%s score=%s url=%s", h.tier.value, h.score_hint, sanitize_url(h.url))

    debug_no_stop = getattr(settings, "DEBUG_NO_STOP", False) or False
    min_urls_debug = 10 if debug_no_stop else 0

    min_candidates = getattr(settings, "MIN_CANDIDATES", 8)
    candidates_map: dict[str, VacuumModel] = {}  # dedup_key -> model
    url_content_cache: dict[str, str] = {}
    seen_urls: set[str] = set()
    pages_done = 0
    urls_attempted = 0
    blocked_domains: Counter = Counter()
    llm_calls_left = [getattr(settings, "MAX_LLM_CALLS", 2)]

    for hit in hits:
        if pages_done >= settings.MAX_PAGES:
            break
        cand_list = list(candidates_map.values())
        if not debug_no_stop and stop_condition(cand_list):
            break
        if debug_no_stop and urls_attempted >= min_urls_debug and stop_condition(cand_list):
            break
        if hit.url in seen_urls:
            continue
        seen_urls.add(hit.url)
        urls_attempted += 1

        # Fetcher: fetch_url с retry по policy
        cr: CrawlResult = fetch_url(hit.url)
        attempts = 0
        while cr.status != FetchStatus.OK and should_retry(cr.status) and attempts < settings.MAX_FETCH_ATTEMPTS:
            attempts += 1
            cr = fetch_url(hit.url)

        report["fetch_status_counts"][cr.status.value] = report["fetch_status_counts"].get(cr.status.value, 0) + 1
        if cr.status == FetchStatus.JS_REQUIRED:
            report["js_required_count"] = report.get("js_required_count", 0) + 1
        if cr.status not in (FetchStatus.OK,):
            try:
                domain = urlparse(cr.final_url or hit.url).netloc or "unknown"
                if cr.status in (FetchStatus.HTTP_403, FetchStatus.BLOCKED):
                    blocked_domains[domain] += 1
            except Exception:
                pass
            report["per_url_extract_stats"][hit.url] = {
                "fetch_status": cr.status.value,
                "http_status": cr.http_status,
                "extracted_models": 0,
                "mode": "none",
            }
            _append_log(f"[URL] tier={hit.tier.value} fetch={cr.status.value}/{cr.http_status or ''} extracted=0 mode=none url={sanitize_url(hit.url)}")
            continue

        report["fetch_ok_count"] += 1
        pages_done += 1

        # Extractor: extract_vacuum_models
        models, mode = extract_vacuum_models(cr.content, cr.final_url, llm_calls_remaining=llm_calls_left)
        report["per_url_extract_stats"][hit.url] = {
            "fetch_status": cr.status.value,
            "http_status": cr.http_status,
            "extracted_models": len(models),
            "mode": mode,
        }
        _append_log(f"[URL] tier={hit.tier.value} fetch={cr.status.value}/{cr.http_status or ''} extracted={len(models)} mode={mode} url={sanitize_url(hit.url)}")

        page_text = BeautifulSoup(cr.content, "html.parser").get_text(separator=" ", strip=True) or cr.content or ""
        url_content_cache[cr.final_url or hit.url] = page_text

        for m in models:
            if not m.model or (m.model or "").strip().lower() == "unknown":
                continue
            m.model = _normalize_model_name(m.model) or m.model
            if not m.model or len(m.model.strip()) < 4:
                continue
            snippet = collect_model_snippets(page_text, m.model, window=250, max_snippets=1)
            ok, reason = is_plausible_vacuum_model(m, snippet)
            if not ok:
                log.debug('[FILTER] drop_candidate model="%s" reason=%s url=%s', m.model[:50], reason, sanitize_url(hit.url))
                continue
            m.coverage = calculate_coverage(m)
            m.source_urls = list(set((m.source_urls or []) + [cr.final_url]))
            m.raw_data = dict(m.raw_data or {})
            m.raw_data["source_tier"] = hit.tier.value
            m.raw_data["source_score_hint"] = hit.score_hint
            key = _dedup_key(m)
            if key in candidates_map:
                _merge_model_into(candidates_map[key], m)
            else:
                candidates_map[key] = m
                report["extracted_models_count"] += 1

    report["pages_ok"] = report["fetch_ok_count"]
    candidates = [m for m in candidates_map.values() if m.model and m.model.strip().lower() != "unknown"]
    report["models_total"] = len(candidates)
    report["fetch_status_counts"] = dict(report["fetch_status_counts"])
    report["top_blocked_domains"] = [d for d, _ in blocked_domains.most_common(5)]

    # Post-crawl enrich: сортировать по coverage ASC, обогащать низкие coverage
    llm_enrich_budget = [getattr(settings, "MAX_LLM_CALLS_ENRICH_PER_RUN", 10)]
    for m in candidates:
        m.coverage = calculate_coverage(m)
    to_enrich = sorted(candidates, key=lambda x: x.coverage or 0.0)
    for m in to_enrich:
        if llm_enrich_budget[0] <= 0 or (m.coverage or 0) >= 0.9:
            continue
        urls_to_try = (m.source_urls or [])[:2]
        for url in urls_to_try:
            if llm_enrich_budget[0] <= 0:
                break
            page_text = url_content_cache.get(url)
            if not page_text:
                continue
            snippets = collect_model_snippets(page_text, m.model or "")
            if not snippets:
                continue
            result = llm_extract_specs(snippets, m.model or "", url, llm_enrich_budget)
            if not result or not isinstance(result.get("evidence"), dict):
                continue
            evidence = result["evidence"]
            filled: list[str] = []
            missing: list[str] = []
            model_name = m.model or ""
            brand = m.brand
            for f in ["price", "navigation_type", "battery_minutes", "mop", "self_empty"]:
                if not _evidence_guard(evidence, f, model_name, brand, url):
                    missing.append(f)
                    continue
                ev = evidence.get(f)
                if ev and isinstance(ev, str) and ev.strip():
                    val = result.get(f)
                    if f == "price" and val is not None:
                        m.price = float(val) if isinstance(val, (int, float)) else None
                        if result.get("currency"):
                            m.currency = str(result["currency"]).strip() or None
                        filled.append(f)
                    elif f == "navigation_type" and val is not None:
                        m.navigation_type = str(val).strip() or None
                        filled.append(f)
                    elif f == "battery_minutes" and val is not None:
                        m.battery_minutes = int(val) if isinstance(val, (int, float)) else None
                        filled.append(f)
                    elif f == "mop" and val is not None:
                        m.mop = val if isinstance(val, bool) else str(val).lower() in ("true", "1", "yes", "да")
                        filled.append(f)
                    elif f == "self_empty" and val is not None:
                        m.self_empty = val if isinstance(val, bool) else str(val).lower() in ("true", "1", "yes", "да")
                        filled.append(f)
                else:
                    missing.append(f)
            if filled:
                m.coverage = calculate_coverage(m)
                m.raw_data = dict(m.raw_data or {})
                m.raw_data["specs_source"] = "llm_snippets"
                m.raw_data["evidence"] = evidence
                log.debug('[ENRICH] model="%s" filled=%s missing=%s url=%s', m.model, filled, missing, sanitize_url(url))
                break  # появление новых полей — прекратить пробовать следующие URL

    _run_second_pass(candidates, report, query)

    for m in candidates:
        m.coverage = calculate_coverage(m)
        m.raw_data = dict(m.raw_data or {})
        m.raw_data["score"] = calculate_score(m, query)

    def _top_sort_key(mod: VacuumModel) -> tuple:
        sc = (mod.raw_data or {}).get("score", 0.0)
        cov = mod.coverage if mod.coverage is not None else 0.0
        return (-sc, -cov)

    sorted_candidates = sorted(candidates, key=_top_sort_key)
    top_3 = sorted_candidates[: settings.MAX_MODELS]

    return top_3, sorted_candidates, report
