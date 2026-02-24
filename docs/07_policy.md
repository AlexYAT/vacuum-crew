# PROMPT 07 — Policy Layer

Реализуй policy.py.

Функции:

should_retry(status)
  retry только TIMEOUT и HTTP_5XX

calculate_coverage(model)
  обязательные:
    price
    navigation_type
    battery_minutes
    mop
    self_empty

stop_condition(models)
  true если:
    >=2 моделей
    средний coverage >=0.6
  ИЛИ лимиты исчерпаны

Добавить лимиты:
  MAX_FETCH_ATTEMPTS
  MAX_PAGES
  MAX_MODELS=3 (MVP)
