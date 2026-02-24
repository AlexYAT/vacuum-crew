"""
Инструменты пайплайна: поиск источников (Brave), загрузка URL, извлечение моделей пылесосов из HTML.
"""
from tools.fetch import fetch_url
from tools.search import search_sources
from tools.extract import extract_vacuum_models

__all__ = ["fetch_url", "search_sources", "extract_vacuum_models"]
