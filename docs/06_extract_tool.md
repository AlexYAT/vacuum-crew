# PROMPT 06 — Extract Tool + LLM fallback

Реализуй tools/extract.py.

Функция:
extract_vacuum_models(html: str, source_url: str) -> list[VacuumModel]

Логика:

1) JSON-LD schema.org/Product
2) HTML parsing (BeautifulSoup)
3) Нормализация:
   suction -> int Pa
   battery -> minutes
   mop/self_empty -> bool

Если coverage < 0.5 И LLM_EXTRACT_ENABLED=true:
  использовать LLM fallback (OpenAI)

LLM требования:
- structured JSON output
- если нет данных в тексте → null
- не выдумывать
- ограничить входной текст (например 20k символов)

Логировать использование LLM fallback.
