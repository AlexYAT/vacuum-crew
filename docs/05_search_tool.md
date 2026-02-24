# PROMPT 05 — Brave Search Tool

Реализуй tools/search.py.

Использовать Brave Search API (ключ обязателен).

Функция:
search_sources(query: str, max_results: int = None) -> list[SourceHit]

Требования:

- max_results брать из config
- учитывать MARKET (FR/EU)
- автоматически определять tier:
  OEM (производители)
  STORE (amazon, fnac, darty, boulanger...)
  REVIEW (rtings, vacuum wars, tomsguide, lesnumeriques...)
  иначе BLOG

- score_hint:
  OEM=1.0
  REVIEW=0.7
  STORE=0.5
  BLOG=0.2

Fallback на другие поисковики НЕ делать.
Если ключа нет — бросать ошибку.
