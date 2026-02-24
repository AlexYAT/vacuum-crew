# PROMPT 08 — CrewAI Agents + Pipeline

Реализуй agents.py.

Агенты:

SourceResearcher → search_sources
Fetcher → fetch_url
Extractor → extract_vacuum_models
Analyst → calculate_coverage
Validator → retry + stop_condition

Процесс:
- sequential
- без памяти
- без reasoning LLM

Функция:
run_pipeline(user_query: str) -> list[VacuumModel]
