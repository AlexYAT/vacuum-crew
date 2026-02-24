"""
Pydantic-схемы для вакуумной системы: типы источников, статусы fetch, модели пылесосов, результаты краула.
Строгая типизация, без бизнес-логики.
"""
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class SourceTier(str, Enum):
    """Тип источника: производитель, магазин, обзор, блог."""

    OEM = "OEM"
    REVIEW = "REVIEW"
    STORE = "STORE"
    BLOG = "BLOG"


class FetchStatus(str, Enum):
    """Статус результата загрузки страницы."""

    OK = "OK"
    INVALID_URL = "INVALID_URL"
    HTTP_404 = "HTTP_404"
    HTTP_403 = "HTTP_403"
    TIMEOUT = "TIMEOUT"
    PAYWALL = "PAYWALL"
    BLOCKED = "BLOCKED"
    JS_REQUIRED = "JS_REQUIRED"
    UNSUPPORTED = "UNSUPPORTED"
    HTTP_5XX = "HTTP_5XX"
    OTHER_ERROR = "OTHER_ERROR"


class SourceHit(BaseModel):
    """Один результат поиска (источник)."""

    url: str
    title: str
    snippet: str
    tier: SourceTier
    score_hint: float = Field(..., ge=0, le=1)


class VacuumModel(BaseModel):
    """Модель робота-пылесоса с атрибутами и метаданными."""

    brand: str | None = None
    model: str = Field(..., description="Обязательное название модели")
    price: float | None = None
    currency: str | None = None
    navigation_type: str | None = None
    suction_power_pa: int | None = None
    battery_minutes: int | None = None
    mop: bool | None = None
    self_empty: bool | None = None
    noise_db: float | None = None
    rating: float | None = None
    source_urls: list[str] = Field(default_factory=list)
    coverage: float | None = None
    raw_data: dict[str, Any] = Field(default_factory=dict)


class CrawlResult(BaseModel):
    """Результат загрузки URL: статус, финальный URL, HTTP-код, контент, ошибка."""

    status: FetchStatus
    final_url: str = ""
    http_status: int | None = None
    content: str = ""
    error_message: str = ""
