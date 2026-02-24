"""
Извлечение моделей пылесосов: JSON-LD Product, review heuristics, embedded JSON (Next.js/NUXT),
LLM name-only fallback. Без генерации "Unknown".
"""
import json
import logging
import re
from typing import Any

from bs4 import BeautifulSoup
from pydantic import ValidationError

from config import sanitize_url, settings, RESULTS_PATH
from policy import calculate_coverage
from schemas import VacuumModel

logger = logging.getLogger(__name__)
MAX_TEXT_FOR_LLM = 20_000
MAX_TEXT_FOR_LLM_NAMES = 12_000
MAX_SNIPPETS_FOR_SPECS = 6_000

BRANDS = ["Roborock", "Dreame", "Ecovacs", "iRobot", "Xiaomi", "Eufy", "Shark", "Samsung"]
BRANDS_RU = ["роборок", "дрим", "ecovacs", "irobot", "сяоми", "xiaomi", "eufy", "shark", "samsung"]
EMBEDDED_JSON_KEYS = ("products", "product", "items", "sku", "model", "name", "title")
MODEL_PATTERNS = [
    re.compile(r"[A-Za-z]\d+\+?", re.I),
    re.compile(r"[A-Za-z]{2}\d+", re.I),
    re.compile(r"[A-Za-z]\d+\s*(?:MaxV|Ultra|Pro|Plus|Max|Revo|Omni)", re.I),
    re.compile(r"[A-Za-z]\s*(?:Revo|MaxV|Omni)", re.I),
    re.compile(r"\b(?:S|Q|X|J|L|R)\d+[\s\-]*(?:MaxV|Ultra|Pro|Revo|Omni|\+)?", re.I),
    re.compile(r"[A-Za-z]\d+\s+[A-Za-z0-9]+", re.I),
    re.compile(r"\b(?:Roborock|Dreame|Ecovacs|iRobot|Xiaomi|Eufy|Shark|Samsung)\s+[A-Za-z0-9\s\-+]+", re.I),
]
JUNK_HEADERS = (
    "best overall", "runner-up", "also great", "how we tested", "faq",
    "best budget", "best value", "our pick", "editor's choice", "quick nav",
    "table of contents", "jump to", "related",
)
COMMON_WORDS = frozenset(
    "best overall runner up also great how we tested faq review buy price amazon".split()
)


def _log_extract(extracted_count: int, mode: str, url: str, extra: str = "") -> None:
    """DEBUG: [EXTRACT] extracted_models mode url (sanitized)."""
    safe_url = sanitize_url(url)
    logger.debug("[EXTRACT] extracted_models=%s mode=%s url=%s %s", extracted_count, mode, safe_url, extra)


def _collect_strings_recursive(obj: Any, out: list[str]) -> None:
    """Рекурсивно собирает все строковые значения из структуры."""
    if isinstance(obj, str):
        s = obj.strip()
        if 4 <= len(s) <= 120:
            out.append(s)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_strings_recursive(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _collect_strings_recursive(v, out)


def _extract_json_from_script(script_text: str) -> Any | None:
    """Пытается извлечь JSON из script: прямой parse, __NEXT_DATA__, __NUXT__."""
    if not script_text or len(script_text) < 10:
        return None
    text = script_text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # __NEXT_DATA__ — скрипт уже содержит только тело, ищем JSON
    idx = text.find("__NEXT_DATA__")
    if idx >= 0:
        rest = text[idx:]
        jstart = rest.find("{")
        if jstart >= 0:
            depth, i = 0, jstart
            while i < len(rest):
                if rest[i] == "{":
                    depth += 1
                elif rest[i] == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(rest[jstart : i + 1])
                        except json.JSONDecodeError:
                            pass
                        break
                i += 1
    # window.__NUXT__=... or __NUXT__=...
    idx = text.find("__NUXT__")
    if idx >= 0:
        eq = text.find("=", idx)
        if eq >= 0:
            jstart = text.find("{", eq)
            if jstart >= 0:
                depth, i = 0, jstart
                while i < len(text):
                    if text[i] == "{":
                        depth += 1
                    elif text[i] == "}":
                        depth -= 1
                        if depth == 0:
                            try:
                                return json.loads(text[jstart : i + 1])
                            except json.JSONDecodeError:
                                pass
                            break
                    i += 1
    return None


def _script_has_product_hints(text: str) -> bool:
    """Проверяет, есть ли в скрипте ключи products/items/... и брендовые токены."""
    lower = (text or "").lower()
    has_keys = any(k in lower for k in EMBEDDED_JSON_KEYS)
    has_brand = any(b.lower() in lower for b in BRANDS) or any(br in lower for br in BRANDS_RU)
    return has_keys and has_brand


def extract_names_from_embedded_json(html: str) -> list[str]:
    """
    Ищет JSON в script (application/json, ld+json, или script с product-ключами).
    __NEXT_DATA__, __NUXT__. Рекурсивно собирает строки, фильтрует по BRANDS/MODEL_PATTERNS.
    Возвращает до 5 кандидатов.
    """
    soup = BeautifulSoup(html, "html.parser")
    candidates: list[str] = []
    seen: set[str] = set()

    for script in soup.find_all("script"):
        stype = (script.get("type") or "").lower()
        content = script.string or ""
        if not content or len(content) < 20:
            continue
        if stype not in ("application/json", "application/ld+json"):
            if not _script_has_product_hints(content):
                continue

        data = _extract_json_from_script(content)
        if data is None:
            continue
        strings: list[str] = []
        _collect_strings_recursive(data, strings)
        for s in strings:
            n = re.sub(r"\s+", " ", s).strip()
            if not n or len(n) < 4 or len(n) > 80:
                continue
            if n.lower() in COMMON_WORDS:
                continue
            if any(j in n.lower() for j in JUNK_HEADERS):
                continue
            if not _is_valid_model_candidate(n):
                continue
            if n not in seen:
                seen.add(n)
                candidates.append(n)
                if len(candidates) >= 5:
                    return candidates
    return candidates[:5]


def extract_candidate_names(soup: BeautifulSoup) -> list[str]:
    """
    Собирает кандидатов из h2/h3, li, strong/b, a (текст+title), data-* атрибуты, img alt, aria-label.
    """
    texts: list[str] = []

    def add(t: str) -> None:
        t = (t or "").strip()
        t = re.sub(r"\s+", " ", t).strip()
        if 4 <= len(t) <= 80:
            texts.append(t)

    for tag in soup.find_all(["h2", "h3", "li", "strong", "b"]):
        add(tag.get_text())
    for a in soup.find_all("a"):
        add(a.get_text())
        add(a.get("title"))
    for tag in soup.find_all(attrs={"data-product-name": True}):
        add(tag.get("data-product-name"))
    for tag in soup.find_all(attrs={"data-title": True}):
        add(tag.get("data-title"))
    for tag in soup.find_all(attrs={"data-name": True}):
        add(tag.get("data-name"))
    for tag in soup.find_all(attrs={"data-product-title": True}):
        add(tag.get("data-product-title"))
    for tag in soup.find_all("img"):
        add(tag.get("alt"))
    for tag in soup.find_all(attrs={"aria-label": True}):
        add(tag.get("aria-label"))

    seen: set[str] = set()
    out: list[str] = []
    for t in texts:
        lower = t.lower()
        if lower in JUNK_HEADERS:
            continue
        if any(j in lower for j in JUNK_HEADERS):
            continue
        norm = t.strip()
        if norm in seen:
            continue
        seen.add(norm)
        out.append(norm)
    return out


def _is_valid_model_candidate(name: str) -> bool:
    """Оставляем кандидата, если содержит бренд ИЛИ матчится на MODEL_PATTERNS."""
    n = name.strip()
    if not n or len(n) < 4:
        return False
    lower = n.lower()
    if lower in COMMON_WORDS:
        return False
    words = set(lower.split())
    if words & COMMON_WORDS and not any(b.lower() in lower for b in BRANDS) and not any(br in lower for br in BRANDS_RU):
        return False
    has_brand = any(b.lower() in lower for b in BRANDS) or any(br in lower for br in BRANDS_RU)
    matches_pattern = any(p.search(n) for p in MODEL_PATTERNS)
    return has_brand or matches_pattern


def _dedup_candidates(candidates: list[str], max_count: int = 3) -> list[str]:
    """Дедупликация: trim, удаление повторов, max 3."""
    seen: set[str] = set()
    out: list[str] = []
    for c in candidates:
        n = c.strip()
        if not n or n in seen:
            continue
        seen.add(n)
        out.append(n)
        if len(out) >= max_count:
            break
    return out


def collect_model_snippets(page_text: str, model_name: str, window: int = 600, max_snippets: int = 3) -> str:
    """
    Ищет вхождения model_name (case-insensitive, пробелы нормализованы), берёт ±window символов,
    склеивает первые max_snippets вхождений через "\\n---\\n".
    """
    if not page_text or not (model_name or "").strip():
        return ""
    parts = re.sub(r"\s+", " ", (model_name or "").strip()).split()
    if not parts:
        return ""
    pattern = r"\s+".join(re.escape(p) for p in parts)
    matches = list(re.finditer(pattern, page_text, re.IGNORECASE))
    if not matches:
        return ""
    snippets: list[str] = []
    for m in matches[:max_snippets]:
        start = max(0, m.start() - window)
        end = min(len(page_text), m.end() + window)
        snippets.append(page_text[start:end].strip())
    return "\n---\n".join(snippets)


def llm_extract_specs(
    snippets: str, model_name: str, source_url: str, llm_calls_remaining: list[int] | None
) -> dict | None:
    """
    LLM извлекает SPECs из snippets. Возвращает dict со strict JSON-форматом.
    Заполняет поле ТОЛЬКО при прямом подтверждении; иначе null.
    evidence обязан содержать короткий фрагмент для каждого заполненного поля.
    """
    if not getattr(settings, "LLM_EXTRACT_ENABLED", True) or not snippets or len(snippets) > MAX_SNIPPETS_FOR_SPECS:
        return None
    if llm_calls_remaining is not None and (not llm_calls_remaining or llm_calls_remaining[0] <= 0):
        return None
    if not settings.OPENAI_API_KEY or not settings.OPENAI_API_KEY.strip():
        return None
    try:
        import openai
    except ImportError:
        return None
    if llm_calls_remaining is not None:
        llm_calls_remaining[0] -= 1
    truncated = snippets[:MAX_SNIPPETS_FOR_SPECS]
    prompt = f"""Extract vacuum robot SPECS from these text snippets. Model: "{model_name}". Source: {source_url}

RULES:
- Fill a field ONLY if there is direct evidence in the snippets. Otherwise use null.
- evidence MUST contain a short fragment of text where the value is stated.
- No guessing. If unclear, use null.

Return valid JSON only (no other text):
{{
  "model": "<string>",
  "price": <number|null>,
  "currency": "RUB"|null,
  "navigation_type": "lidar"|"vslam"|"gyro"|"random"|null,
  "suction_power_pa": <number|null>,
  "battery_minutes": <number|null>,
  "mop": <true|false|null>,
  "self_empty": <true|false|null>,
  "noise_db": <number|null>,
  "rating": <number|null>,
  "evidence": {{
    "price": "<fragment or null>",
    "navigation_type": "<fragment or null>",
    "battery_minutes": "<fragment or null>",
    "mop": "<fragment or null>",
    "self_empty": "<fragment or null>"
  }}
}}

Snippets:
{truncated}"""
    try:
        client = openai.OpenAI(api_key=settings.OPENAI_API_KEY)
        resp = client.chat.completions.create(
            model=settings.OPENAI_MODEL,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
        )
        content = (resp.choices[0].message.content or "").strip()
        return json.loads(content)
    except Exception as e:
        logger.exception("LLM specs extraction failed: %s", e)
        return None


def make_model_from_name(name: str, source_url: str, name_source: str = "headers_lists_bold") -> VacuumModel:
    """Создаёт VacuumModel из имени. raw_data: extracted_from, name_source."""
    n = (name or "").strip()
    brand = None
    for b in BRANDS:
        if b.lower() in n.lower():
            brand = b
            break
    return VacuumModel(
        brand=brand,
        model=n,
        source_urls=[source_url],
        raw_data={"extracted_from": "review_heuristics", "name_source": name_source},
    )


def _parse_json_ld(html: str) -> list[dict[str, Any]]:
    """Извлекает JSON-LD schema.org/Product из HTML."""
    soup = BeautifulSoup(html, "html.parser")
    products: list[dict[str, Any]] = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "{}")
            if isinstance(data, dict) and data.get("@type") == "Product":
                products.append(data)
            elif isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("@type") == "Product":
                        products.append(item)
        except (json.JSONDecodeError, TypeError):
            continue
    return products


def _norm_suction(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, (float, str)):
        s = str(value).replace(",", ".").strip()
        num = re.search(r"[\d.]+", s)
        if num:
            pa = int(float(num.group()))
            if "kpa" in s.lower() or "k pa" in s.lower():
                pa *= 1000
            return pa if pa > 0 else None
    return None


def _norm_battery_minutes(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and value > 0:
        return value
    s = str(value).lower()
    num = re.search(r"[\d.]+", s)
    if not num:
        return None
    n = int(float(num.group()))
    if "hour" in s or "h " in s or "hr" in s:
        n *= 60
    return n if n > 0 else None


def _norm_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    s = str(value).lower().strip()
    if s in ("1", "true", "yes", "oui", "да"):
        return True
    if s in ("0", "false", "no", "non", "нет"):
        return False
    return None


def _model_from_json_ld(ld: dict[str, Any], source_url: str) -> VacuumModel | None:
    """Собирает VacuumModel из JSON-LD Product."""
    name = ld.get("name") or ld.get("sku") or ""
    name = str(name).strip()
    if not name or name.lower() == "unknown":
        return None
    brand = None
    if isinstance(ld.get("brand"), dict):
        brand = ld["brand"].get("name")
    elif isinstance(ld.get("brand"), str):
        brand = ld["brand"]
    price = None
    currency = None
    off = ld.get("offers")
    if isinstance(off, dict):
        price = off.get("price")
        currency = off.get("priceCurrency")
    elif isinstance(off, list) and off:
        price = off[0].get("price") if isinstance(off[0], dict) else None
        currency = off[0].get("priceCurrency") if isinstance(off[0], dict) else None
    if price is not None:
        try:
            price = float(price)
        except (TypeError, ValueError):
            price = None
    suction = _norm_suction(ld.get("additionalProperty") or ld.get("suction") or ld.get("suctionPower"))
    if not suction and isinstance(ld.get("additionalProperty"), list):
        for p in ld["additionalProperty"]:
            if isinstance(p, dict) and (p.get("name") or "").lower() in ("suction", "suction power"):
                suction = _norm_suction(p.get("value"))
                break
    battery = _norm_battery_minutes(ld.get("battery") or ld.get("batteryLife"))
    return VacuumModel(
        brand=brand,
        model=name,
        price=price,
        currency=currency,
        navigation_type=ld.get("navigationType"),
        suction_power_pa=suction,
        battery_minutes=battery,
        mop=_norm_bool(ld.get("mop")),
        self_empty=_norm_bool(ld.get("selfEmpty") or ld.get("self_empty")),
        noise_db=float(ld["noise"]) if isinstance(ld.get("noise"), (int, float)) else None,
        rating=float(ld["aggregateRating"].get("ratingValue")) if isinstance(ld.get("aggregateRating"), dict) else None,
        source_urls=[source_url],
        raw_data=ld,
    )


def _review_heuristics_extract(soup: BeautifulSoup, source_url: str) -> list[VacuumModel]:
    """Review heuristics: extract_candidate_names -> BRANDS/MODEL_PATTERNS -> make_model_from_name."""
    candidates = extract_candidate_names(soup)
    valid = [c for c in candidates if _is_valid_model_candidate(c)]
    deduped = _dedup_candidates(valid, max_count=3)
    models: list[VacuumModel] = []
    for name in deduped:
        try:
            models.append(make_model_from_name(name, source_url))
        except ValidationError:
            continue
    return models


def _llm_extract_names_only(text: str, source_url: str, llm_calls_remaining: list[int] | None) -> list[VacuumModel]:
    """
    LLM fallback ТОЛЬКО для имён. Ответ: {"models": [{"name": "...", "evidence": "..."}]}.
    Принимаем модель только если evidence непустой и name в тексте.
    """
    if not getattr(settings, "LLM_EXTRACT_ENABLED", True):
        return []
    if llm_calls_remaining is not None and (not llm_calls_remaining or llm_calls_remaining[0] <= 0):
        return []
    if not settings.OPENAI_API_KEY or not settings.OPENAI_API_KEY.strip():
        logger.warning("LLM names fallback skipped: OPENAI_API_KEY not set")
        return []
    try:
        import openai
    except ImportError:
        return []
    if llm_calls_remaining is not None:
        llm_calls_remaining[0] -= 1
    mid = len(text) // 2
    chunk = text[:MAX_TEXT_FOR_LLM_NAMES] + "\n...[MIDDLE]...\n" + text[max(0, mid - 2000):mid + 2000]
    chunk = chunk[:MAX_TEXT_FOR_LLM_NAMES + 5000]
    prompt = (
        "Extract vacuum robot model NAMES from the text. Return valid JSON only. "
        "Return ONLY names that appear in the text. "
        'JSON format: {"models": [{"name": "Roborock S8", "evidence": "short fragment"}, ...]}. '
        "If none found, return {\"models\": []}. Do not invent names.\n\nText:\n"
    ) + chunk
    try:
        client = openai.OpenAI(api_key=settings.OPENAI_API_KEY)
        resp = client.chat.completions.create(
            model=settings.OPENAI_MODEL,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
        )
        content = (resp.choices[0].message.content or "").strip()
        raw = json.loads(content)
        items = raw.get("models", [])
        if not isinstance(items, list):
            return []
        out: list[VacuumModel] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = (item.get("name") or "").strip()
            evidence = (item.get("evidence") or "").strip()
            if not name or name.lower() == "unknown":
                continue
            if not evidence or name not in text:
                continue
            try:
                m = make_model_from_name(name, source_url, name_source="llm_names")
                out.append(m)
            except ValidationError:
                continue
        return out[:3]
    except Exception as e:
        logger.exception("LLM names extraction failed: %s", e)
        return []


def extract_vacuum_models(
    html: str,
    source_url: str,
    llm_calls_remaining: list[int] | None = None,
) -> tuple[list[VacuumModel], str]:
    """
    Порядок: 1) JSON-LD Product 2) Review heuristics 3) Embedded JSON 4) LLM names (если 0).
    Возвращает (models, mode).
    """
    source_url = source_url or ""
    models: list[VacuumModel] = []
    seen_models: set[str] = set()
    mode = "none"

    for ld in _parse_json_ld(html):
        m = _model_from_json_ld(ld, source_url)
        if m and m.model and m.model.lower() != "unknown" and m.model not in seen_models:
            models.append(m)
            seen_models.add(m.model)
    if models:
        for m in models:
            m.coverage = calculate_coverage(m)
        _log_extract(len(models), "jsonld", source_url)
        return models[:3], "jsonld"

    soup = BeautifulSoup(html, "html.parser")
    heuristics = _review_heuristics_extract(soup, source_url)
    for m in heuristics:
        if m.model and m.model.lower() != "unknown" and m.model not in seen_models:
            m.coverage = calculate_coverage(m)
            models.append(m)
            seen_models.add(m.model)
    if models:
        _log_extract(len(models), "review_heuristics", source_url)
        return models[:3], "review_heuristics"

    emb = extract_names_from_embedded_json(html)
    emb_valid = [c for c in emb if _is_valid_model_candidate(c)]
    emb_kept = _dedup_candidates(emb_valid, max_count=3)
    embedded_models = []
    for name in emb_kept:
        try:
            embedded_models.append(make_model_from_name(name, source_url, name_source="embedded_json"))
        except ValidationError:
            continue
    _log_extract(len(embedded_models), "embedded_json", source_url,
                 extra=f"embedded_json_candidates={len(emb)} kept={len(emb_kept)}")
    for m in embedded_models:
        if m.model and m.model.lower() != "unknown" and m.model not in seen_models:
            m.coverage = calculate_coverage(m)
            models.append(m)
            seen_models.add(m.model)
    if models:
        return models[:3], "embedded_json"

    max_llm = getattr(settings, "MAX_LLM_CALLS", 0)
    if max_llm > 0 and (llm_calls_remaining is None or llm_calls_remaining[0] > 0):
        text = soup.get_text(separator=" ", strip=True) or html
        llm_models = _llm_extract_names_only(text, source_url, llm_calls_remaining)
        for m in llm_models:
            if m.model and m.model.lower() != "unknown" and m.model not in seen_models:
                m.coverage = calculate_coverage(m)
                models.append(m)
                seen_models.add(m.model)
        if models:
            _log_extract(len(models), "llm_names", source_url)
            return models[:3], "llm_names"

    _log_extract(0, "none", source_url)
    return [], "none"
