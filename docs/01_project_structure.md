# PROMPT 01 — Созение структуры CrewAI проекта

Создай Python-проект для многоагентной системы подбора робот-пылесосов на CrewAI.

Требования:

Python 3.11+
Pydantic v2
requests
BeautifulSoup
crewai

Структура:

vacuum_crew.py
agents.py
policy.py
schemas.py
config.py
requirements.txt
.env.example

tools/
  __init__.py
  search.py
  fetch.py
  extract.py

results/
  results.json (создать пустой JSON объект {})
  progress.log (создать пустой файл)

Правила:
- НЕ писать бизнес-логику
- В каждом файле добавить docstring с описанием назначения
- НЕ генерировать код реализации пока
- Только структура и каркас

После создания выведи дерево проекта.
