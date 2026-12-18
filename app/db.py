"""Подключение к SQLite и применение схемы."""

import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SQL_DIR = ROOT / "sql"
DEFAULT_DB_PATH = ROOT / "data" / "app.db"


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Открывает соединение. Путь: аргумент, затем APP_DB_PATH, затем data/app.db.

    check_same_thread=False: FastAPI может создать соединение в одном потоке пула,
    а выполнить обработчик в другом. Соединение одно на запрос и не делится между запросами.
    """
    db_path = str(path or os.environ.get("APP_DB_PATH") or DEFAULT_DB_PATH)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_conn():
    """Зависимость FastAPI: соединение на время одного запроса."""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def load_sql(name: str) -> str:
    return (SQL_DIR / name).read_text(encoding="utf-8")


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(load_sql("schema.sql"))
