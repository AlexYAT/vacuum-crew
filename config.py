"""
Централизованная конфигурация приложения.
Все модули импортируют settings из config.py; os.environ не используется напрямую.
"""
import logging
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings

load_dotenv()


class Settings(BaseSettings):
    """Настройки из .env и переменных окружения."""

    BRAVE_API_KEY: str = Field(..., description="Brave Search API key (обязательный)")
    OPENAI_API_KEY: str | None = Field(default=None, description="OpenAI API key (optional)")
    OPENAI_MODEL: str = Field(default="gpt-4o-mini", description="OpenAI model for LLM fallback")
    HTTP_TIMEOUT_SECS: int = Field(default=20, ge=1, le=120, description="HTTP request timeout")
    MAX_FETCH_RETRIES: int = Field(default=2, ge=0, description="Max retries for fetch")
    RESULTS_DIR: str = Field(default="results", description="Directory for results and logs")
    MAX_SEARCH_RESULTS: int = Field(default=8, ge=1, le=50, description="Max Brave search results")
    USER_AGENT: str = Field(
        default="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36",
        description="HTTP User-Agent",
    )
    LLM_EXTRACT_ENABLED: bool = Field(default=True, description="Enable LLM fallback for extraction")
    MAX_LLM_CALLS: int = Field(default=2, ge=0, description="Max LLM name-extraction calls per run (0=disabled)")
    MAX_LLM_CALLS_ENRICH: int = Field(default=5, ge=0, description="Max LLM enrich specs calls per run (0=disabled)")
    MAX_LLM_CALLS_ENRICH_PER_RUN: int = Field(default=10, ge=0, description="Max LLM enrich calls in post-crawl phase")
    MAX_LLM_CALLS_SECOND_PASS: int = Field(default=12, ge=0, description="Max LLM calls for second-pass spec enrichment")
    MIN_CANDIDATES: int = Field(default=8, ge=1, description="Minimum candidates to collect before stop")
    ALLOW_OEM_HEURISTICS: bool = Field(default=True, description="OEM heuristic: /support/, /spec/, /product/ + brand in domain")
    MARKET: str = Field(default="RU", description="Market/region (RU, FR, EU, etc.)")
    MARKET_CITY: str = Field(default="Новосибирск", description="City for local search (e.g. Новосибирск)")
    SEARCH_LANGUAGE: str = Field(default="ru-RU", description="Brave search language (ru-RU, fr-FR, etc.)")
    SEARCH_COUNTRY: str = Field(default="RU", description="Brave search country (RU, FR, etc.)")
    PREFERRED_CURRENCY: str = Field(default="RUB", description="Preferred currency (RUB, EUR, etc.)")
    MAX_FETCH_ATTEMPTS: int = Field(default=3, ge=1, description="Max fetch attempts per URL")
    MAX_PAGES: int = Field(default=10, ge=1, description="Max pages to crawl")
    MAX_MODELS: int = Field(default=3, ge=1, description="Max vacuum models to collect (MVP)")
    DEBUG: bool = Field(default=False, description="Enable debug logging")
    LOG_LEVEL: str = Field(default="INFO", description="INFO|WARNING|ERROR|DEBUG")
    LOG_FORMAT: str = Field(
        default="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        description="Log format string",
    )
    ALLOW_URL_QUERY_IN_LOGS: bool = Field(default=False, description="Include query string in logged URLs")
    DEBUG_NO_STOP: bool = Field(default=False, description="If true: ignore stop_condition, process min 10 URLs")
    DUMP_HTML_ON_JS_REQUIRED: bool = Field(default=False, description="If true: save HTML to dumps/ when JS_REQUIRED")

    model_config = {"env_file": ".env", "extra": "ignore"}


settings = Settings()

RESULTS_PATH = Path(settings.RESULTS_DIR)
RESULTS_PATH.mkdir(parents=True, exist_ok=True)


def sanitize_url(url: str | None) -> str:
    """Убирает query и fragment из URL для безопасного логирования."""
    if not url or not str(url).strip():
        return "-"
    try:
        parts = urlsplit(str(url).strip())
        scheme = parts.scheme or "https"
        netloc = parts.netloc or ""
        path = (parts.path or "/").rstrip("/") or "/"
        return f"{scheme}://{netloc}{path}"
    except Exception:
        return "-"


def setup_logging() -> None:
    """Настройка уровня логирования. При DEBUG поднимает до DEBUG."""
    level_name = (getattr(settings, "LOG_LEVEL", "INFO") or "INFO").upper()
    if getattr(settings, "DEBUG", False):
        level_name = "DEBUG"
    level = getattr(logging, level_name, logging.INFO)
    fmt = getattr(settings, "LOG_FORMAT", "%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logging.basicConfig(level=level, format=fmt)
    if level_name != "DEBUG":
        for name in ("urllib3", "httpx", "openai", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
