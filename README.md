# Vacuum Crew — многоагентная система подбора робот-пылесосов

Python-проект для сбора и сравнения моделей робот-пылесосов: поиск источников (Brave Search), загрузка страниц, извлечение данных (JSON-LD, HTML, LLM), расчёт coverage и сохранение top-3.

**Требования:** Python 3.11+

## Goal

Автоматический сбор кандидатов робот-пылесосов по запросу, извлечение обязательных полей (price, navigation_type, battery, mop, self_empty), обогащение через snippets + LLM, ранжирование по score и сохранение top-3 в results.json.

## Architecture

Пайплайн: Search (Brave) → Fetch (HTTP) → Extract (JSON-LD / heuristics / embedded JSON / LLM) → Enrich (snippets + LLM specs) → Second-pass (model-specific OEM/spec search) → Sort by coverage/score → Top-3.

```
[User Query] → [Search Sources] → [Fetch URLs] → [Extract Models]
       ↓              ↓                 ↓              ↓
  build_queries   search_sources    fetch_url    extract_vacuum_models
       ↓              ↓                 ↓              ↓
  [Enrich] → [Second-pass] → [Score] → [Top-3] → results.json
```

## Install

```bash
python -m venv .venv
source .venv/bin/activate   # Linux/macOS
# .\.venv\Scripts\Activate.ps1   # Windows PowerShell
pip install -r requirements.txt
```

## Env Setup

```bash
cp .env.example .env
```

В `.env` обязательно указать `BRAVE_API_KEY`. Опционально — `OPENAI_API_KEY` для LLM enrich.

## Run

```bash
python vacuum_crew.py
```

С запросом (если поддерживается через CLI):

```bash
python vacuum_crew.py "робот пылесос до 60000 руб"
```

Только second-pass (загрузить candidates из results.json):

```bash
python vacuum_crew.py --second-pass-only
```

## Example Output

```
--- TOP-3 (по score) ---
  1. Roborock S8 Pro Ultra (brand=Roborock) score=7.2
     Причины: self_empty, mop, lidar, coverage=1.00
  2. Dreame X30 (brand=Dreame) score=6.8
     ...
--- Сравнение кандидатов ---
| model | price | navigation | battery | mop | self_empty | coverage | sources |
...
--- Предупреждения ---
  Блокируемые домены: example.com
  Чаще всего отсутствуют: price(3), battery_minutes(2)
```

## Limitations

- **CAPTCHA/403** — некоторые домены блокируют роботов; ожидаются BLOCKED/HTTP_403.
- **Динамические сайты** — JS-heavy страницы помечаются как JS_REQUIRED; без headless-браузера данные не извлекаются.
- **Coverage** — зависит от качества источников; при низком coverage топ-3 могут быть неполными.

## Disclaimer

Образовательный проект. Использование Brave Search API и OpenAI — по их ToS. Соблюдайте robots.txt и политику сайтов. Доступность источников и корректность данных не гарантируются.

## License

MIT — см. [LICENSE](LICENSE).
