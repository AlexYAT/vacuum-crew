# PROMPT 03 — Pydantic схемы

Реализуй schemas.py.

1) Enum SourceTier:
OEM
REVIEW
STORE
BLOG

2) Enum FetchStatus:
OK
INVALID_URL
HTTP_404
HTTP_403
TIMEOUT
PAYWALL
BLOCKED
UNSUPPORTED
HTTP_5XX
OTHER_ERROR

3) SourceHit:
url
title
snippet
tier
score_hint

4) VacuumModel:
brand
model (обязательное)
price
currency
navigation_type
suction_power_pa
battery_minutes
mop (bool)
self_empty (bool)
noise_db
rating
source_urls (list[str])
coverage
raw_data (dict)

5) CrawlResult:
status
final_url
http_status
content
error_message

Строгая типизация.
Без логики.
