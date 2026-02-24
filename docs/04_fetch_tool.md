# PROMPT 04 — Fetch Tool

Реализуй tools/fetch.py.

Функция:
fetch_url(url: str) -> CrawlResult

Требования:

- requests
- timeout из config
- user-agent из config
- без retry внутри

Статусы:

INVALID_URL
HTTP_404
HTTP_403
HTTP_5XX
TIMEOUT
BLOCKED (если признаки bot protection)
PAYWALL (если признаки paywall)
OK

Вернуть CrawlResult.
