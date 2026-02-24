"""
Загрузка страницы по URL. CrawlResult: OK, HTTP_4xx/5xx, TIMEOUT, BLOCKED, JS_REQUIRED, PAYWALL.
Логи: INFO — статус/домен, DEBUG — метрики (html_len, text_len, title).
"""
import hashlib
import logging
from urllib.parse import urlparse

import requests

from bs4 import BeautifulSoup
from config import sanitize_url, settings, RESULTS_PATH

logger = logging.getLogger(__name__)
from schemas import CrawlResult, FetchStatus

MAX_CONTENT_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_DUMP_BYTES = 200 * 1024  # 200 KB
TEXT_LEN_JS_SHELL_THRESHOLD = 500
TEXT_LEN_CAPTCHA_SUSPICIOUS = 300

# Явные маркеры капчи/антибот (для BLOCKED)
BLOCKED_CAPTCHA_INDICATORS = (
    "cloudflare",
    "attention required",
    "captcha",
    "verify you are human",
    "access denied",
    "incapsula",
    "akamai",
    "ddos",
    "доступ ограничен",
    "проверка браузера",
)
# Маркеры JS shell (enable javascript — страница пустая без рендера)
JS_REQUIRED_INDICATORS = (
    "enable javascript",
    "turn on javascript",
    "please enable cookies",
    "javascript required",
    "включите javascript",
)
# Явные paywall
PAYWALL_INDICATORS = (
    "subscribe to continue",
    "оформите подписку",
    "подписка",
    "members only",
    "sign in to continue",
)


def _build_error_message(
    reason: str,
    content_type: str | None = None,
    server: str | None = None,
    final_url: str | None = None,
    original_url: str = "",
) -> str:
    parts = [f"reason={reason}"]
    if content_type:
        parts.append(f"content_type={content_type}")
    if server:
        parts.append(f"server={server}")
    if final_url and final_url != original_url:
        parts.append(f"final_url={final_url}")
    return " ".join(parts)


def _log_fetch(status: FetchStatus, http_status: int | None, url: str, final_url: str, reason: str) -> None:
    domain = urlparse(final_url or url).netloc or "-"
    safe_url = sanitize_url(final_url or url)
    logger.info("[FETCH] status=%s http=%s domain=%s url=%s reason=%s", status.value, http_status or "", domain, safe_url, reason)
    try:
        RESULTS_PATH.mkdir(parents=True, exist_ok=True)
        with open(RESULTS_PATH / "progress.log", "a", encoding="utf-8") as f:
            f.write(f"[FETCH] status={status.value} http={http_status or ''} domain={domain} url={safe_url} reason={reason}\n")
    except OSError:
        pass


def _log_fetch_meta(
    http_status: int,
    status: FetchStatus,
    html_len: int,
    text_len: int,
    ratio: float,
    title: str,
    url: str,
) -> None:
    if not getattr(settings, "DEBUG", False):
        return
    safe_url = sanitize_url(url)
    title_safe = (title or "")[:50].replace('"', "'")
    logger.debug("[FETCH_META] http=%s status=%s html_len=%s text_len=%s ratio=%.3f title=%s url=%s", http_status, status.value, html_len, text_len, ratio, title_safe, safe_url)
    try:
        RESULTS_PATH.mkdir(parents=True, exist_ok=True)
        with open(RESULTS_PATH / "progress.log", "a", encoding="utf-8") as f:
            f.write(f"[FETCH_META] http={http_status} status={status.value} html_len={html_len} text_len={text_len} ratio={ratio:.3f} title=\"{title_safe}\" url={safe_url}\n")
    except OSError:
        pass


def _dump_html_on_js_required(html: str, url: str) -> str | None:
    """Сохраняет html в results/dumps/<domain>_<hash>.html. Возвращает путь или None."""
    if not getattr(settings, "DUMP_HTML_ON_JS_REQUIRED", False):
        return None
    try:
        parsed = urlparse(url)
        domain = (parsed.netloc or "unknown").replace(":", "_").replace(".", "_")
        h = hashlib.sha256(html[:MAX_DUMP_BYTES].encode("utf-8", errors="replace")).hexdigest()[:12]
        dumps_dir = RESULTS_PATH / "dumps"
        dumps_dir.mkdir(parents=True, exist_ok=True)
        path = dumps_dir / f"{domain}_{h}.html"
        chunk = html[:MAX_DUMP_BYTES]
        path.write_text(chunk, encoding="utf-8", errors="replace")
        try:
            with open(RESULTS_PATH / "progress.log", "a", encoding="utf-8") as f:
                f.write(f"[DUMP] saved={path} url={sanitize_url(url)}\n")
        except OSError:
            pass
        return str(path)
    except Exception:
        return None


def _default_headers(url: str) -> dict[str, str]:
    accept_lang = getattr(settings, "SEARCH_LANGUAGE", None) or "ru-RU,ru;q=0.8,en;q=0.7"
    return {
        "User-Agent": settings.USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": accept_lang,
        "Accept-Encoding": "gzip, deflate, br",
        "Referer": "https://www.google.com/",
        "Connection": "keep-alive",
    }


def _compute_content_metrics(text: str) -> tuple[int, int, float, str]:
    """Возвращает (html_len, text_len, text_ratio, title)."""
    html_len = len(text)
    title = ""
    text_len = 0
    try:
        soup = BeautifulSoup(text[:MAX_CONTENT_BYTES], "html.parser")
        title_tag = soup.find("title")
        title = (title_tag.get_text() if title_tag else "").strip()[:80]
        body_text = soup.get_text(separator=" ", strip=True)
        text_len = len(body_text)
    except Exception:
        pass
    ratio = text_len / max(html_len, 1)
    return html_len, text_len, ratio, title


def _has_captcha_markers(lower: str) -> bool:
    return any(m in lower for m in BLOCKED_CAPTCHA_INDICATORS)


def _has_js_required_markers(lower: str) -> bool:
    return any(m in lower for m in JS_REQUIRED_INDICATORS)


def _has_paywall_markers(lower: str) -> bool:
    return any(m in lower for m in PAYWALL_INDICATORS)


def _is_captcha_title(title: str) -> bool:
    t = (title or "").lower()
    return any(
        m in t for m in ("captcha", "attention required", "доступ ограничен", "проверка браузера", "verify")
    )


def fetch_url(url: str) -> CrawlResult:
    """
    Загружает страницу. Возвращает CrawlResult.
    Классификация 200: BLOCKED (явная капча) | JS_REQUIRED (пустой JS shell) | PAYWALL | OK.
    """
    url = (url or "").strip()
    if not url:
        err = _build_error_message("invalid_url")
        _log_fetch(FetchStatus.INVALID_URL, None, url, url, "invalid_url")
        return CrawlResult(status=FetchStatus.INVALID_URL, error_message=err)
    try:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            err = _build_error_message("invalid_url")
            _log_fetch(FetchStatus.INVALID_URL, None, url, url, "invalid_url")
            return CrawlResult(status=FetchStatus.INVALID_URL, final_url=url, error_message=err)
    except Exception as e:
        err = _build_error_message("invalid_url") + f" ({e})"
        _log_fetch(FetchStatus.INVALID_URL, None, url, url, "invalid_url")
        return CrawlResult(status=FetchStatus.INVALID_URL, final_url=url, error_message=err)

    headers = _default_headers(url)
    try:
        resp = requests.get(url, timeout=settings.HTTP_TIMEOUT_SECS, headers=headers)
    except requests.exceptions.Timeout:
        err = _build_error_message("timeout")
        _log_fetch(FetchStatus.TIMEOUT, None, url, url, "timeout")
        return CrawlResult(status=FetchStatus.TIMEOUT, final_url=url, error_message=err)
    except requests.exceptions.RequestException as e:
        err = _build_error_message("request_error") + f" ({e})"
        _log_fetch(FetchStatus.OTHER_ERROR, None, url, url, "request_error")
        return CrawlResult(status=FetchStatus.OTHER_ERROR, final_url=url, error_message=err)

    final_url = resp.url or url
    content_type = resp.headers.get("Content-Type")
    server = resp.headers.get("Server")
    raw = resp.content
    status_code = resp.status_code

    try:
        text = raw.decode("utf-8", errors="replace")
    except Exception:
        text = raw.decode("latin-1", errors="replace")
    if len(raw) > MAX_CONTENT_BYTES:
        text = text[:MAX_CONTENT_BYTES]
    truncated_note = " reason=truncated" if len(raw) > MAX_CONTENT_BYTES else ""
    lower = text.lower()

    # 404
    if status_code == 404:
        err = _build_error_message("http_404", content_type, server, final_url, url) + truncated_note
        _log_fetch(FetchStatus.HTTP_404, 404, url, final_url, "http_404")
        return CrawlResult(
            status=FetchStatus.HTTP_404,
            final_url=final_url,
            http_status=404,
            content=text[:5000],
            error_message=err.strip(),
        )

    # 403 / 429: BLOCKED только если есть маркеры капчи
    if status_code in (403, 429):
        if _has_captcha_markers(lower):
            reason = "blocked_captcha"
            err = _build_error_message(reason, content_type, server, final_url, url) + truncated_note
            _log_fetch(FetchStatus.BLOCKED, status_code, url, final_url, reason)
            return CrawlResult(
                status=FetchStatus.BLOCKED,
                final_url=final_url,
                http_status=status_code,
                content=text[:5000],
                error_message=err.strip(),
            )
        err = _build_error_message("http_403", content_type, server, final_url, url) + truncated_note
        _log_fetch(FetchStatus.HTTP_403, status_code, url, final_url, "http_403")
        return CrawlResult(
            status=FetchStatus.HTTP_403,
            final_url=final_url,
            http_status=status_code,
            content=text[:5000],
            error_message=err.strip(),
        )

    # 5xx
    if 500 <= status_code < 600:
        err = _build_error_message("http_5xx", content_type, server, final_url, url) + truncated_note
        _log_fetch(FetchStatus.HTTP_5XX, status_code, url, final_url, "http_5xx")
        return CrawlResult(
            status=FetchStatus.HTTP_5XX,
            final_url=final_url,
            http_status=status_code,
            content=text[:5000],
            error_message=err.strip(),
        )

    # Прочие HTTP коды
    if status_code != 200:
        err = _build_error_message(f"http_{status_code}", content_type, server, final_url, url) + truncated_note
        _log_fetch(FetchStatus.OTHER_ERROR, status_code, url, final_url, f"http_{status_code}")
        return CrawlResult(
            status=FetchStatus.OTHER_ERROR,
            final_url=final_url,
            http_status=status_code,
            content=text[:5000],
            error_message=err.strip(),
        )

    # HTTP 200: метрики контента
    html_len, text_len, text_ratio, title = _compute_content_metrics(text)

    # 1) BLOCKED — только явная капча/антибот
    if _has_captcha_markers(lower):
        if _is_captcha_title(title):
            reason = "blocked_captcha_title"
            err = _build_error_message(reason, content_type, server, final_url, url) + truncated_note
            _log_fetch(FetchStatus.BLOCKED, 200, url, final_url, reason)
            _log_fetch_meta(200, FetchStatus.BLOCKED, html_len, text_len, text_ratio, title, url)
            return CrawlResult(
                status=FetchStatus.BLOCKED,
                final_url=final_url,
                http_status=200,
                content=text[:5000],
                error_message=err.strip(),
            )
        if text_len < TEXT_LEN_CAPTCHA_SUSPICIOUS:
            reason = "blocked_captcha_low_text"
            err = _build_error_message(reason, content_type, server, final_url, url) + truncated_note
            _log_fetch(FetchStatus.BLOCKED, 200, url, final_url, reason)
            _log_fetch_meta(200, FetchStatus.BLOCKED, html_len, text_len, text_ratio, title, url)
            return CrawlResult(
                status=FetchStatus.BLOCKED,
                final_url=final_url,
                http_status=200,
                content=text[:5000],
                error_message=err.strip(),
            )

    # 2) JS_REQUIRED — пустая страница + enable javascript
    if text_len < TEXT_LEN_JS_SHELL_THRESHOLD and _has_js_required_markers(lower) and not _has_captcha_markers(lower):
        reason = "js_required"
        err = _build_error_message(reason, content_type, server, final_url, url) + truncated_note
        _log_fetch(FetchStatus.JS_REQUIRED, 200, url, final_url, reason)
        _log_fetch_meta(200, FetchStatus.JS_REQUIRED, html_len, text_len, text_ratio, title, url)
        _dump_html_on_js_required(text, url)
        return CrawlResult(
            status=FetchStatus.JS_REQUIRED,
            final_url=final_url,
            http_status=200,
            content=text[:5000],
            error_message=err.strip(),
        )

    # 3) PAYWALL — только при достаточном тексте (не пустая заглушка)
    if text_len > 500 and _has_paywall_markers(lower):
        reason = "paywall"
        err = _build_error_message(reason, content_type, server, final_url, url) + truncated_note
        _log_fetch(FetchStatus.PAYWALL, 200, url, final_url, reason)
        _log_fetch_meta(200, FetchStatus.PAYWALL, html_len, text_len, text_ratio, title, url)
        return CrawlResult(
            status=FetchStatus.PAYWALL,
            final_url=final_url,
            http_status=200,
            content=text[:5000],
            error_message=err.strip(),
        )

    # 4) OK
    _log_fetch(FetchStatus.OK, 200, url, final_url, "ok")
    _log_fetch_meta(200, FetchStatus.OK, html_len, text_len, text_ratio, title, url)
    err_msg = _build_error_message("truncated" if truncated_note else "ok", content_type, server, final_url, url).strip() if truncated_note else ""
    return CrawlResult(
        status=FetchStatus.OK,
        final_url=final_url,
        http_status=200,
        content=text,
        error_message=err_msg,
    )
