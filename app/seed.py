"""Загрузка тестовых данных из data/seed.json при первом запуске."""

import json
import sqlite3
from pathlib import Path

from app import services
from app.db import ROOT
from app.money import to_kopecks

SEED_PATH = ROOT / "data" / "seed.json"


def seed_if_empty(conn: sqlite3.Connection, path: Path = SEED_PATH) -> bool:
    """Загружает seed, если в БД ещё нет товаров. Возвращает True, если загрузил."""
    if conn.execute("SELECT 1 FROM products LIMIT 1").fetchone():
        return False
    load_seed(conn, json.loads(Path(path).read_text(encoding="utf-8")))
    return True


def load_seed(conn: sqlite3.Connection, data: dict) -> None:
    with conn:
        for m in data["marketplaces"]:
            conn.execute("INSERT INTO marketplaces (code, name) VALUES (?, ?)", (m["code"], m["name"]))
        for p in data["products"]:
            conn.execute("INSERT INTO products (sku, name) VALUES (?, ?)", (p["sku"], p["name"]))

    mp = {r["code"]: r["id"] for r in conn.execute("SELECT id, code FROM marketplaces")}
    pr = {r["sku"]: r["id"] for r in conn.execute("SELECT id, sku FROM products")}

    with conn:
        for p in data["products"]:
            for code, ext_ids in p.get("external_ids", {}).items():
                for ext_id in ext_ids:
                    conn.execute(
                        "INSERT INTO product_marketplace_ids (product_id, marketplace_id, external_id) "
                        "VALUES (?, ?, ?)",
                        (pr[p["sku"]], mp[code], ext_id),
                    )

    # Операции идут через сервисы: та же валидация и пересчёт FIFO, что и при ручном вводе.
    for p in data["purchases"]:
        services.add_purchase(conn, pr[p["sku"]], p["date"], p["qty"], to_kopecks(p["unit_cost"]))
    for s in data["sales"]:
        services.add_sale(conn, pr[s["sku"]], mp[s["marketplace"]], s["date"], s["qty"],
                          to_kopecks(s["unit_price"]), external_id=s.get("external_id"))
    for e in data["expenses"]:
        for expense_type in services.EXPENSE_TYPES:
            if expense_type in e:
                services.add_expense(conn, pr[e["sku"]], mp[e["marketplace"]], e["date"],
                                     expense_type, to_kopecks(e[expense_type]))
