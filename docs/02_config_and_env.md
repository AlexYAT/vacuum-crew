# PROMPT 02 — Централизованный конфиг

Реализуй config.py.

Требования:

Использовать python-dotenv.

Переменные:

BRAVE_API_KEY (обязательный)
OPENAI_API_KEY (optional)
OPENAI_MODEL (default "gpt-4o-mini")
HTTP_TIMEOUT_SECS (default 20)
MAX_FETCH_RETRIES (default 2)
RESULTS_DIR (default "results")
MAX_SEARCH_RESULTS (default 8)
USER_AGENT (дефолт браузерный)
LLM_EXTRACT_ENABLED (default true)
MARKET (default "FR")

Требования:
- Все модули должны импортировать settings из config.py
- НЕ использовать os.environ напрямую в других файлах
- Добавить .env.example с комментариями

Покажи diff изменений.
