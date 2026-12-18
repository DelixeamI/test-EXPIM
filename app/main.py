"""Точка входа: uvicorn app.main:app"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import api, pages
from app.db import connect, init_db
from app.seed import seed_if_empty

APP_DIR = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # При первом запуске создаём схему и загружаем тестовые данные.
    conn = connect()
    try:
        init_db(conn)
        seed_if_empty(conn)
    finally:
        conn.close()
    yield


app = FastAPI(title="Управленческая аналитика", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
app.include_router(api.router)
app.include_router(pages.router)
