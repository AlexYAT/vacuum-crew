"""
Политики пайплайна: retry по статусу, расчёт coverage модели, условие остановки и лимиты.
"""
from config import settings
from schemas import FetchStatus, VacuumModel


def should_retry(status: FetchStatus) -> bool:
    """Retry только для TIMEOUT и HTTP_5XX."""
    return status in (FetchStatus.TIMEOUT, FetchStatus.HTTP_5XX)


def calculate_coverage(model: VacuumModel) -> float:
    """
    Возвращает долю заполненности обязательных полей (0..1).
    Обязательные: price, navigation_type, battery_minutes, mop, self_empty.
    """
    required = [
        model.price is not None,
        model.navigation_type is not None and bool(str(model.navigation_type).strip()),
        model.battery_minutes is not None,
        model.mop is not None,
        model.self_empty is not None,
    ]
    if not required:
        return 0.0
    return sum(required) / len(required)


def stop_condition(candidates: list[VacuumModel]) -> bool:
    """
    True если можно остановить: >= MIN_CANDIDATES и avg_coverage >= 0.90,
    либо лимиты исчерпаны (обрабатываются в цикле).
    """
    min_cand = getattr(settings, "MIN_CANDIDATES", 8)
    if len(candidates) < min_cand:
        return False
    coverages = [calculate_coverage(m) for m in candidates]
    avg = sum(coverages) / len(coverages) if coverages else 0.0
    return avg >= 0.90


def calculate_score(model: VacuumModel, user_query: str = "") -> float:
    """
    Простой score: +2 self_empty, +1 mop, +1 lidar, +1 price<=60k (если в query есть 60000/руб/до),
    + coverage*3.
    """
    score = 0.0
    if model.self_empty is True:
        score += 2
    if model.mop is True:
        score += 1
    if model.navigation_type and str(model.navigation_type).strip().lower() == "lidar":
        score += 1
    q = (user_query or "").lower()
    if model.price is not None and any(x in q for x in ("60000", "60 000", "60к", "60k", "руб", "до")):
        if model.price <= 60000:
            score += 1
    cov = model.coverage if model.coverage is not None else calculate_coverage(model)
    score += cov * 3
    return score


# Лимиты берутся из config
MAX_FETCH_ATTEMPTS = settings.MAX_FETCH_ATTEMPTS
MAX_PAGES = settings.MAX_PAGES
MAX_MODELS = settings.MAX_MODELS
