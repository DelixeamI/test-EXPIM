"""Отчёт на эталонных данных задания (БД в памяти, seed из data/seed.json). Суммы в копейках."""

import pytest

from app import services
from app.report import build_report, details, group_rows
from app.services import ValidationError

R = 100  # копеек в рубле


def by_pair(report):
    return {(row.sku, row.marketplace_code): row.figures for row in report.rows}


def stock_by_sku(report):
    return {s.sku: (s.qty, s.value) for s in report.stock}


def test_reference_report_by_product_and_marketplace(conn):
    pairs = by_pair(build_report(conn))

    assert set(pairs) == {("A", "ozon"), ("A", "wb"), ("B", "ozon")}

    a_ozon, a_wb, b_ozon = pairs["A", "ozon"], pairs["A", "wb"], pairs["B", "ozon"]
    assert (a_ozon.revenue, a_ozon.cogs, a_ozon.expenses, a_ozon.profit) == (3000 * R, 1800 * R, 550 * R, 650 * R)
    assert (a_wb.revenue, a_wb.cogs, a_wb.expenses, a_wb.profit) == (1500 * R, 1000 * R, 300 * R, 200 * R)
    assert (b_ozon.revenue, b_ozon.cogs, b_ozon.expenses, b_ozon.profit) == (2400 * R, 1200 * R, 440 * R, 760 * R)
    # Расходы по видам: А/Ozon 300 + 100 + 150.
    assert (a_ozon.commission, a_ozon.logistics, a_ozon.ads) == (300 * R, 100 * R, 150 * R)


def test_reference_totals_margin_and_stock(conn):
    report = build_report(conn)
    total = report.total

    assert total.revenue == 6900 * R
    assert total.cogs == 4000 * R
    assert total.expenses == 1290 * R
    assert total.profit == 1610 * R
    assert total.margin == pytest.approx(1610 / 6900)
    assert round(total.margin * 100, 1) == 23.3

    assert stock_by_sku(report) == {"A": (1, 1000 * R), "B": (3, 1800 * R)}
    assert report.stock_value == 2800 * R


def test_backdated_purchase_recalculates_fifo_for_existing_sales(conn, ids):
    # Партия 30.11 встаёт в начало очереди и меняет себестоимость уже проведённых продаж.
    services.add_purchase(conn, ids.A, "2026-11-30", 2, 500 * R)

    report = build_report(conn)
    pairs = by_pair(report)
    assert pairs["A", "ozon"].cogs == 1000 * R  # 2 × 500 вместо 800 + 1000
    assert pairs["A", "wb"].cogs == 800 * R     # партия 01.12 вместо 1000
    assert pairs["B", "ozon"].cogs == 1200 * R  # другой товар не затронут
    assert report.total.profit == (6900 - 3000 - 1290) * R
    # Остаток А: 3 шт. из партии 03.12 по 1000.
    assert stock_by_sku(report)["A"] == (3, 3000 * R)


def _db_state(conn):
    return (
        conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0],
        conn.execute("SELECT * FROM fifo_allocations ORDER BY id").fetchall(),
    )


def test_sale_exceeding_stock_is_rejected_and_nothing_is_saved(conn, ids):
    before = _db_state(conn)

    # Б: остаток 3 шт.
    with pytest.raises(ValidationError, match="Товар Б: продажа 08.12.2026 на 4 шт., на эту дату доступно 3 шт."):
        services.add_sale(conn, ids.B, ids.wb, "2026-12-08", 4, 1200 * R)

    # А: продажа задним числом 02.12, когда пришла только 1 шт.
    with pytest.raises(ValidationError, match="Товар А: продажа 02.12.2026 на 2 шт., на эту дату доступно 1 шт."):
        services.add_sale(conn, ids.A, ids.wb, "2026-12-02", 2, 1500 * R)

    assert _db_state(conn) == before
    assert build_report(conn).total.cogs == 4000 * R


def test_backdated_sale_that_starves_existing_sale_explains_why(conn, ids):
    # 04.12 на складе А 4 шт., новая продажа 2 шт. проходит сама по себе,
    # но тогда проведённой продаже 06.12 не остаётся ни одной штуки.
    before = _db_state(conn)
    with pytest.raises(ValidationError) as exc:
        services.add_sale(conn, ids.A, ids.ozon, "2026-12-04", 2, 1500 * R)
    assert str(exc.value) == (
        "Продажа не сохранена: она забирает остаток у уже проведённой продажи. "
        "Товар А: продажа 06.12.2026 на 1 шт., на эту дату доступно 0 шт."
    )
    assert _db_state(conn) == before


@pytest.mark.parametrize("qty, price", [(0, 100), (10**6 + 1, 100), (1, -1), (1, 10**12 + 1), (10**30, 100)])
def test_out_of_range_values_are_rejected(conn, ids, qty, price):
    with pytest.raises(ValidationError):
        services.add_sale(conn, ids.B, ids.ozon, "2026-12-08", qty, price)
    with pytest.raises(ValidationError):
        services.add_purchase(conn, ids.B, "2026-12-08", qty, price)


def test_period_filter(conn):
    # Один день: только продажа и расходы А/Ozon от 05.12.
    report = build_report(conn, "2026-12-05", "2026-12-05")
    pairs = by_pair(report)
    assert set(pairs) == {("A", "ozon")}
    assert (report.total.revenue, report.total.cogs, report.total.expenses, report.total.profit) == (
        3000 * R, 1800 * R, 550 * R, 650 * R)
    # Остатки на 05.12: А — 2 шт. по 1000, Б — вся партия 5 шт. по 600.
    assert stock_by_sku(report) == {"A": (2, 2000 * R), "B": (5, 3000 * R)}

    # 06.12–07.12: А/WB и Б/Ozon.
    report = build_report(conn, "2026-12-06", "2026-12-07")
    assert set(by_pair(report)) == {("A", "wb"), ("B", "ozon")}
    assert report.total.revenue == 3900 * R
    assert report.total.profit == 960 * R
    assert report.stock_value == 2800 * R

    # Период без операций.
    report = build_report(conn, "2026-11-01", "2026-11-30")
    assert report.rows == []
    assert report.total.margin is None
    assert report.stock_value == 0


def assert_details_match(conn, period, product_id, marketplace_id, figures):
    d = details(conn, *period, product_id=product_id, marketplace_id=marketplace_id)
    returns_amount = sum(r["amount"] for r in d["returns"])
    returns_cost = sum(r["cost"] for r in d["returns"])
    assert sum(s["revenue"] for s in d["sales"]) - returns_amount == figures.revenue
    assert sum(a["cost"] for a in d["allocations"]) - returns_cost == figures.cogs
    assert sum(e["amount"] for e in d["expenses"]) == figures.expenses
    assert returns_amount == figures.returns


def test_return_reduces_revenue_and_cogs_in_return_period_and_restores_stock(conn, ids):
    sale_id = conn.execute("SELECT id FROM sales WHERE external_id = 'OZ-S-0001'").fetchone()[0]
    services.add_return(conn, sale_id, "2026-12-09", 1)

    # Период продажи не меняется: возврат относится к дате возврата.
    assert build_report(conn, "2026-12-05", "2026-12-05").total.profit == 650 * R

    # Период возврата: −1500 выручки, −1000 себестоимости (возвращена последняя списанная единица, партия 03.12).
    a_ozon = by_pair(build_report(conn, "2026-12-09", "2026-12-09"))["A", "ozon"]
    assert (a_ozon.qty_returned, a_ozon.returns, a_ozon.revenue, a_ozon.cogs, a_ozon.profit) == (
        1, 1500 * R, -1500 * R, -1000 * R, -500 * R)

    report = build_report(conn)
    assert report.total.revenue == 5400 * R
    assert report.total.cogs == 3000 * R
    assert report.total.profit == 1110 * R
    assert stock_by_sku(report)["A"] == (2, 2000 * R)
    for row in report.rows:
        assert_details_match(conn, (None, None), row.product_id, row.marketplace_id, row.figures)

    # Вернуть больше проданного нельзя.
    with pytest.raises(ValidationError, match="осталось невозвращённых 1 шт."):
        services.add_return(conn, sale_id, "2026-12-10", 2)


def test_details_add_up_to_report_figures(conn):
    # Детализация по каждой связке и по итогу должна сходиться с отчётом до копейки.
    for period in [(None, None), ("2026-12-06", "2026-12-07")]:
        report = build_report(conn, *period)
        cases = [(row.product_id, row.marketplace_id, row.figures) for row in report.rows]
        cases.append((None, None, report.total))
        for product_id, marketplace_id, figures in cases:
            assert_details_match(conn, period, product_id, marketplace_id, figures)
        assert sum(lot["value_left"] for lot in details(conn, *period)["lots"]) == report.stock_value


def test_grouping_by_product_and_by_marketplace(conn):
    report = build_report(conn)

    by_product = {r.sku: r.figures for r in group_rows(report.rows, "product")}
    assert {sku: (f.revenue, f.cogs, f.expenses, f.profit) for sku, f in by_product.items()} == {
        "A": (4500 * R, 2800 * R, 850 * R, 850 * R),
        "B": (2400 * R, 1200 * R, 440 * R, 760 * R),
    }
    by_marketplace = {r.marketplace_code: r.figures for r in group_rows(report.rows, "marketplace")}
    assert {mp: f.profit for mp, f in by_marketplace.items()} == {"ozon": 1410 * R, "wb": 200 * R}

    # Детализация по одному товару или одной площадке сходится с разрезом.
    for row in group_rows(report.rows, "product") + group_rows(report.rows, "marketplace"):
        assert_details_match(conn, (None, None), row.product_id, row.marketplace_id, row.figures)

    with pytest.raises(ValidationError):
        group_rows(report.rows, "unknown")


def test_details_show_fifo_lots_for_sale(conn, ids):
    d = details(conn, product_id=ids.A, marketplace_id=ids.ozon)
    assert [(a["purchase_date"], a["qty"], a["cost"]) for a in d["allocations"]] == [
        ("2026-12-01", 1, 800 * R),
        ("2026-12-03", 1, 1000 * R),
    ]
    assert [(lot["purchase_date"], lot["qty_left"]) for lot in d["lots"]] == [("2026-12-03", 1)]


def test_invalid_period_is_rejected(conn):
    with pytest.raises(ValidationError, match="позже"):
        build_report(conn, "2026-12-07", "2026-12-05")
    with pytest.raises(ValidationError, match="Некорректная дата"):
        build_report(conn, "05.12.2026", None)
