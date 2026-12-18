"""Имитация API площадок: внешние ID, идемпотентность, изменения задним числом, возвраты."""

import pytest

from app import services
from app.integrations import import_batch, raw_events
from app.services import ValidationError
from app.report import build_report

R = 100  # копеек в рубле


def count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_first_batch_maps_external_ids_and_applies_return(conn):
    stats = import_batch(conn, "batch_1")
    assert stats == {"new": 5, "changed": 0, "unchanged": 0, "processed": 4, "errors": 1}

    # Продажа WB-B-0001 сопоставлена с Товаром Б, возврат OZ-R-1001 найден по внешнему ID продажи OZ-S-0001.
    report = build_report(conn)
    assert report.total.revenue == (6900 + 1300 - 1500) * R
    assert report.total.cogs == (4000 + 600 - 1000) * R
    assert report.total.expenses == (1290 + 195 + 60) * R
    assert report.total.profit == 1555 * R
    assert report.stock_value == 3200 * R

    # Несопоставленный товар не теряется: событие ждёт с понятной ошибкой.
    errors = [e for e in raw_events(conn) if e["error"]]
    assert [(e["external_id"], e["error"]) for e in errors] == [
        ("OZ-S-9001", "Товар площадки 'OZ-X-9999' не сопоставлен с товаром системы")
    ]


def test_repeated_import_creates_no_duplicates(conn):
    import_batch(conn, "batch_1")
    before = (count(conn, "sales"), count(conn, "returns"), count(conn, "expenses"),
              build_report(conn).total.profit)

    stats = import_batch(conn, "batch_1")
    assert (stats["new"], stats["changed"], stats["unchanged"]) == (0, 0, 5)
    after = (count(conn, "sales"), count(conn, "returns"), count(conn, "expenses"),
             build_report(conn).total.profit)
    assert after == before


def test_backdated_change_from_marketplace_updates_operation(conn):
    import_batch(conn, "batch_1")
    stats = import_batch(conn, "batch_2")
    # Комиссия WB-E-1001 исправлена (195 → 180), продажа OZ-S-1002 новая, остальное без изменений.
    assert (stats["new"], stats["changed"], stats["unchanged"]) == (1, 1, 4)

    commission = conn.execute("SELECT amount FROM expenses WHERE external_id = 'WB-E-1001'").fetchone()[0]
    assert commission == 180 * R
    assert count(conn, "expenses") == 3 * 3 + 2  # seed: 3 связки × 3 вида; + 2 из API, без дублей

    # OZ-S-1002 (10.12, 2 шт.) берёт остаток партии 03.12 и вернувшуюся 09.12 единицу — обе по 1000.
    report = build_report(conn)
    assert report.total.revenue == (6900 + 1300 - 1500 + 3000) * R
    assert report.total.cogs == (4000 + 600 - 1000 + 2000) * R
    assert report.total.expenses == (1290 + 180 + 60) * R
    assert report.total.profit == 2570 * R
    assert report.stock_value == 1200 * R  # Товар А продан полностью, Товар Б — 2 шт. по 600


def test_upsert_of_existing_sale_recalculates_fifo(conn, ids):
    # Площадка уменьшила продажу OZ-S-0001 задним числом: 2 шт. → 1 шт.
    sale_id, created = services.upsert_sale(conn, ids.ozon, "OZ-S-0001", ids.A, "2026-12-05", 1, 1500 * R)
    assert created is False
    assert count(conn, "sales") == 3

    report = build_report(conn)
    a_ozon = next(r.figures for r in report.rows if (r.sku, r.marketplace_code) == ("A", "ozon"))
    assert (a_ozon.revenue, a_ozon.cogs) == (1500 * R, 800 * R)
    assert report.total.cogs == 3000 * R
    assert report.stock_value == 3800 * R  # Товар А: 2 шт. по 1000

    # Увеличить сверх остатка нельзя: обновление откатывается целиком.
    with pytest.raises(ValidationError, match="доступно"):
        services.upsert_sale(conn, ids.ozon, "OZ-S-0001", ids.A, "2026-12-05", 5, 1500 * R)
    assert conn.execute("SELECT qty FROM sales WHERE id = ?", (sale_id,)).fetchone()[0] == 1
