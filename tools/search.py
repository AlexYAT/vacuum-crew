"""
Поиск источников через Brave Search API. Определение tier (OEM, STORE, REVIEW, BLOG) и score_hint.
"""
import logging
from urllib.parse import urlparse

import requests

from config import sanitize_url, settings
from schemas import SourceHit, SourceTier

logger = logging.getLogger(__name__)

BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"

# Домены производителей (OEM) — мировые
OEM_DOMAINS = (
    "roborock.com", "ecovacs.com", "dreame.tech", "xiaomi.com", "samsung.com", "lg.com",
    "irobot.com", "neato.com", "philips.com", "electrolux.com", "miele.com", "vorwerk.com",
    "sharkclean.com", "eufylife.com", "roborock.", "irobot.", "ecovacs.", "dreame.",
)
# Магазины (STORE): EU/FR + RU
STORE_DOMAINS = (
    "amazon.", "fnac.", "darty.", "boulanger.", "cdiscount.", "ldlc.", "materiel.net",
    "rueducommerce", "rakuten.", "aliexpress.", "gearbest.",
    "market.yandex.ru", "dns-shop.ru", "mvideo.ru", "eldorado.ru", "citilink.ru",
    "ozon.ru", "wildberries.ru", "sbermegamarket.ru", "aliexpress.ru",
)
# Обзоры (REVIEW): EU/US + RU
REVIEW_DOMAINS = (
    "rtings.", "vacuumwars", "tomsguide", "lesnumeriques", "techradar", "cnet.",
    "theverge", "wirecutter", "which.co", "trustedreviews", "expertreviews",
    "ixbt.com", "ferra.ru", "mobile-review.com", "4pda.to", "trashbox.ru", "hi-tech.mail.ru",
)


def build_queries(user_query: str, market: str, city: str) -> list[str]:
    """
    Генерирует 5–7 запросов под заданный market и city.
    Для RU: общие запросы + site:market.yandex.ru, dns-shop.ru, mvideo.ru + обзор + цена.
    """
    market = (market or "RU").upper()
    city = (city or "").strip()
    base = (user_query or "").strip() or "робот пылесос"
    queries: list[str] = []
    if market == "RU":
        base_ru = base or "робот пылесос"
        queries.append(f"{base_ru} станция самоочистки lidar")
        queries.append(f"лучший робот пылесос станция самоочистки 2025 2026")
        queries.append(f"робот пылесос станция самоочистки site:market.yandex.ru")
        queries.append(f"робот пылесос станция самоочистки site:dns-shop.ru")
        queries.append(f"робот пылесос станция самоочистки site:mvideo.ru")
        queries.append(f"{base_ru} обзор")
        if city:
            queries.append(f"{base_ru} цена {city}")
    else:
        queries.append(base or "robot vacuum")
    return queries[:7]


def _tier_and_score(
    display_url: str, url: str, query: str = "", brand: str | None = None
) -> tuple[SourceTier, float]:
    """
    Определяет tier и score_hint по URL/display_url.
    OEM=1.0, REVIEW=0.7, STORE=0.5, BLOG=0.2.
    OEM heuristics: /support/, /spec/, /product/ + brand в домене.
    """
    combined = (display_url or "").lower() + " " + (url or "").lower()
    q = (query or "").lower()
    store_boost = 0.05 if "новосибирск" in q else 0.0
    for d in OEM_DOMAINS:
        if d in combined:
            return SourceTier.OEM, 1.0
    if getattr(settings, "ALLOW_OEM_HEURISTICS", True) and brand:
        brand_lower = brand.lower()
        if brand_lower in combined:
            path = (url or "").lower()
            if "/support/" in path or "/spec" in path or "/product/" in path:
                return SourceTier.OEM, 0.8
    for d in STORE_DOMAINS:
        if d in combined:
            return SourceTier.STORE, 0.5 + store_boost
    for d in REVIEW_DOMAINS:
        if d in combined:
            return SourceTier.REVIEW, 0.7
    return SourceTier.BLOG, 0.2


def search_spec_sources_for_model(
    model_name: str, brand: str | None
) -> tuple[list[SourceHit], list[str]]:
    """
    Поиск URL для конкретной модели (OEM, specs, обзоры).
    Если brand None — query без бренда (только model_name).
    Возвращает (hits, queries_used).
    """
    if not model_name or not model_name.strip():
        return [], []
    mn = model_name.strip()
    country = getattr(settings, "SEARCH_COUNTRY", None) or getattr(settings, "MARKET", "RU").upper()
    language = getattr(settings, "SEARCH_LANGUAGE", "ru-RU")
    if country == "EU":
        country = "FR"
    queries: list[str] = []
    if brand:
        queries.append(f"{brand} {mn} спецификации характеристики")
        queries.append(f"{brand} {mn} site:roborock.com OR site:ecovacs.com OR site:dreame.tech")
    queries.append(f"{mn} робот пылесос характеристики")
    queries.append(f"{mn} robot vacuum specs")
    queries = queries[:5]
    all_hits: list[SourceHit] = []
    seen_urls: set[str] = set()
    for q in queries:
        hits = search_sources(q, max_results=5)
        for h in hits:
            tier, score = _tier_and_score(h.url, h.url, q, brand)
            if h.url not in seen_urls:
                seen_urls.add(h.url)
                all_hits.append(
                    SourceHit(
                        url=h.url,
                        title=h.title,
                        snippet=h.snippet,
                        tier=tier,
                        score_hint=score,
                    )
                )
    tier_order = {SourceTier.OEM: 0, SourceTier.REVIEW: 1, SourceTier.STORE: 2, SourceTier.BLOG: 3}
    all_hits.sort(key=lambda x: (tier_order.get(x.tier, 4), -x.score_hint))
    return all_hits[:15], queries


def search_sources(query: str, max_results: int | None = None) -> list[SourceHit]:
    """
    Ищет источники по запросу через Brave Search API.
    Параметры: language=SEARCH_LANGUAGE, country=SEARCH_COUNTRY.
    """
    if not settings.BRAVE_API_KEY or not settings.BRAVE_API_KEY.strip():
        raise ValueError("BRAVE_API_KEY is required for Brave Search API")

    count = max_results if max_results is not None else settings.MAX_SEARCH_RESULTS
    country = getattr(settings, "SEARCH_COUNTRY", None) or settings.MARKET.upper()
    if country == "EU":
        country = "FR"
    language = getattr(settings, "SEARCH_LANGUAGE", None) or "ru-RU"
    if settings.MARKET.upper() in ("FR", "EU"):
        country = "FR"
        language = "fr-FR"

    params = {
        "q": query,
        "count": min(count, 20),
        "country": country,
        "language": language,
    }
    headers = {
        "Accept": "application/json",
        "X-Subscription-Token": settings.BRAVE_API_KEY,
    }

    resp = requests.get(
        BRAVE_SEARCH_URL,
        params=params,
        headers=headers,
        timeout=settings.HTTP_TIMEOUT_SECS,
    )
    resp.raise_for_status()
    data = resp.json()

    web = data.get("web") or {}
    results = web.get("results") or []
    hits: list[SourceHit] = []
    for r in results[:count]:
        url = (r.get("url") or "").strip()
        if not url:
            continue
        title = (r.get("title") or "").strip()
        snippet = (r.get("description") or "").strip()
        tier, score_hint = _tier_and_score(r.get("display_url") or url, url, query)
        domain = urlparse(url).netloc or "-"
        logger.debug("[SEARCH_HIT] tier=%s score=%s domain=%s url=%s", tier.value, score_hint, domain, sanitize_url(url))
        hits.append(
            SourceHit(
                url=url,
                title=title,
                snippet=snippet,
                tier=tier,
                score_hint=min(1.0, score_hint),
                )
        )
    market = getattr(settings, "MARKET", "RU")
    city = getattr(settings, "MARKET_CITY", "")
    logger.debug("[SEARCH] query_hits=%s market=%s city=%s", len(hits), market, city)
    return hits
