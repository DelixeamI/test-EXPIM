"""Отчётный слой: только чтение.

Суммы отчёта считает SQL (sql/report.sql, sql/stock.sql). Здесь — проверка периода,
итоги, маржинальность, детализация показателей и списки операций.
Все суммы в копейках.
"""

import sqlite3
from dataclasses import dataclass, field, fields

from app.db import load_sql
from app.services import ValidationError, parse_date

# Границы «без ограничения» для периода. ISO-даты сравниваются как строки.
MIN_DATE = "0001-01-01"
MAX_DATE = "9999-12-31"

EXPENSE_LABELS = {"commission": "Комиссия", "logistics": "Логистика", "ads": "Реклама"}


@dataclass
class Figures:
    qty_sold: int = 0
    qty_returned: int = 0
    returns: int = 0  # сумма возвратов по цене продажи; уже вычтена из revenue
    revenue: int = 0  # выручка за вычетом возвратов
    cogs: int = 0
    commission: int = 0
    logistics: int = 0
    ads: int = 0
    expenses: int = 0
    profit: int = 0

    @property
    def margin(self) -> float | None:
        """Прибыль / выручка. None, если выручки нет."""
        return self.profit / self.revenue if self.revenue else None

    def add(self, other: "Figures") -> None:
        for f in fields(self):
            setattr(self, f.name, getattr(self, f.name) + getattr(other, f.name))

    def to_dict(self) -> dict:
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data["margin"] = self.margin
        return data


@dataclass
class PairRow:
    """Строка отчёта. В разрезе «по товарам» поля площадки пустые, «по площадкам» — поля товара."""

    product_id: int | None
    sku: str | None
    product_name: str | None
    marketplace_id: int | None
    marketplace_code: str | None
    marketplace_name: str | None
    figures: Figures


GROUPINGS = {"pair": "Товар × площадка", "product": "По товарам", "marketplace": "По площадкам"}


def group_rows(rows: list[PairRow], by: str) -> list[PairRow]:
    """Сворачивает строки «товар × площадка» по товару или по площадке (суммы без пересчёта формул)."""
    if by == "pair":
        return rows
    if by not in GROUPINGS:
        raise ValidationError(f"Неизвестный разрез: {by!r}")
    groups: dict[int, PairRow] = {}
    for r in rows:
        if by == "product":
            key = r.product_id
            group = groups.setdefault(key, PairRow(r.product_id, r.sku, r.product_name,
                                                   None, None, None, Figures()))
        else:
            key = r.marketplace_id
            group = groups.setdefault(key, PairRow(None, None, None, r.marketplace_id,
                                                   r.marketplace_code, r.marketplace_name, Figures()))
        group.figures.add(r.figures)
    name = (lambda g: g.product_name) if by == "product" else (lambda g: g.marketplace_name)
    return sorted(groups.values(), key=name)


@dataclass
class StockRow:
    product_id: int
    sku: str
    product_name: str
    qty: int
    value: int


@dataclass
class Report:
    date_from: str | None
    date_to: str | None
    rows: list[PairRow]
    total: Figures
    stock: list[StockRow] = field(default_factory=list)

    @property
    def stock_value(self) -> int:
        return sum(s.value for s in self.stock)

    def to_dict(self) -> dict:
        return {
            "date_from": self.date_from,
            "date_to": self.date_to,
            "rows": [
                {
                    "product_id": r.product_id, "sku": r.sku, "product_name": r.product_name,
                    "marketplace_id": r.marketplace_id, "marketplace_code": r.marketplace_code,
                    "marketplace_name": r.marketplace_name, **r.figures.to_dict(),
                }
                for r in self.rows
            ],
            "total": self.total.to_dict(),
            "stock": [vars(s) for s in self.stock],
            "stock_value": self.stock_value,
        }


def normalize_period(date_from: str | None, date_to: str | None) -> tuple[str | None, str | None]:
    """Пустая строка = без ограничения. Проверяет формат и порядок дат."""
    df = parse_date(date_from) if date_from else None
    dt = parse_date(date_to) if date_to else None
    if df and dt and df > dt:
        raise ValidationError("Дата начала периода позже даты окончания")
    return df, dt


def _stock_lots(conn: sqlite3.Connection, as_of: str | None) -> list[sqlite3.Row]:
    return conn.execute(load_sql("stock.sql"), {"as_of": as_of or MAX_DATE}).fetchall()


def build_report(conn: sqlite3.Connection, date_from: str | None = None,
                 date_to: str | None = None) -> Report:
    df, dt = normalize_period(date_from, date_to)
    params = {"date_from": df or MIN_DATE, "date_to": dt or MAX_DATE}

    figure_names = [f.name for f in fields(Figures)]
    rows = []
    total = Figures()
    for r in conn.execute(load_sql("report.sql"), params):
        figures = Figures(**{name: r[name] for name in figure_names})
        total.add(figures)
        rows.append(PairRow(r["product_id"], r["sku"], r["product_name"], r["marketplace_id"],
                            r["marketplace_code"], r["marketplace_name"], figures))

    # Остатки — на конец периода; без периода — по всем внесённым операциям.
    stock: dict[int, StockRow] = {}
    for lot in _stock_lots(conn, dt):
        row = stock.setdefault(
            lot["product_id"], StockRow(lot["product_id"], lot["sku"], lot["product_name"], 0, 0)
        )
        row.qty += lot["qty_left"]
        row.value += lot["value_left"]
    return Report(df, dt, rows, total, list(stock.values()))


# --- детализация ---------------------------------------------------------------

_PAIR_FILTER = (
    "(:product_id IS NULL OR {t}.product_id = :product_id) "
    "AND (:marketplace_id IS NULL OR {t}.marketplace_id = :marketplace_id)"
)


def details(conn: sqlite3.Connection, date_from: str | None = None, date_to: str | None = None,
            product_id: int | None = None, marketplace_id: int | None = None) -> dict:
    """Операции, из которых сложились показатели отчёта.

    Выручка = Σ sales.revenue − Σ returns.amount; себестоимость = Σ allocations.cost − Σ returns.cost.
    Фильтры те же, что у отчёта: период и, при необходимости, товар и площадка.
    Остатки по партиям — на конец периода и только по товару (площадки у остатка нет).
    """
    df, dt = normalize_period(date_from, date_to)
    params = {
        "date_from": df or MIN_DATE, "date_to": dt or MAX_DATE,
        "product_id": product_id, "marketplace_id": marketplace_id,
    }

    sales = conn.execute(
        f"""
        SELECT s.id, s.sale_date, pr.name AS product_name, m.name AS marketplace_name,
               s.qty, s.unit_price, s.qty * s.unit_price AS revenue,
               COALESCE((SELECT SUM(fa.qty * p.unit_cost)
                         FROM fifo_allocations fa JOIN purchases p ON p.id = fa.purchase_id
                         WHERE fa.sale_id = s.id), 0) AS cogs
        FROM sales s
        JOIN products pr ON pr.id = s.product_id
        JOIN marketplaces m ON m.id = s.marketplace_id
        WHERE s.sale_date BETWEEN :date_from AND :date_to AND {_PAIR_FILTER.format(t="s")}
        ORDER BY s.sale_date, s.id
        """,
        params,
    ).fetchall()

    returns = conn.execute(
        f"""
        SELECT r.id, r.return_date, s.sale_date, pr.name AS product_name, m.name AS marketplace_name,
               r.qty, s.unit_price, r.qty * s.unit_price AS amount,
               COALESCE((SELECT SUM(ra.qty * p.unit_cost)
                         FROM return_allocations ra JOIN purchases p ON p.id = ra.purchase_id
                         WHERE ra.return_id = r.id), 0) AS cost
        FROM returns r
        JOIN sales s ON s.id = r.sale_id
        JOIN products pr ON pr.id = s.product_id
        JOIN marketplaces m ON m.id = s.marketplace_id
        WHERE r.return_date BETWEEN :date_from AND :date_to AND {_PAIR_FILTER.format(t="s")}
        ORDER BY r.return_date, r.id
        """,
        params,
    ).fetchall()

    allocations = conn.execute(
        f"""
        SELECT fa.sale_id, s.sale_date, m.name AS marketplace_name, pr.name AS product_name,
               p.id AS purchase_id, p.purchase_date, fa.qty, p.unit_cost, fa.qty * p.unit_cost AS cost
        FROM fifo_allocations fa
        JOIN sales s ON s.id = fa.sale_id
        JOIN purchases p ON p.id = fa.purchase_id
        JOIN products pr ON pr.id = s.product_id
        JOIN marketplaces m ON m.id = s.marketplace_id
        WHERE s.sale_date BETWEEN :date_from AND :date_to AND {_PAIR_FILTER.format(t="s")}
        ORDER BY s.sale_date, s.id, p.purchase_date, p.id
        """,
        params,
    ).fetchall()

    expenses = conn.execute(
        f"""
        SELECT e.id, e.expense_date, pr.name AS product_name, m.name AS marketplace_name,
               e.expense_type, e.amount
        FROM expenses e
        JOIN products pr ON pr.id = e.product_id
        JOIN marketplaces m ON m.id = e.marketplace_id
        WHERE e.expense_date BETWEEN :date_from AND :date_to AND {_PAIR_FILTER.format(t="e")}
        ORDER BY e.expense_date, e.id
        """,
        params,
    ).fetchall()

    lots = [
        lot for lot in _stock_lots(conn, dt)
        if lot["qty_left"] > 0 and (product_id is None or lot["product_id"] == product_id)
    ]

    return {
        "date_from": df,
        "date_to": dt,
        "sales": [dict(r) for r in sales],
        "returns": [dict(r) for r in returns],
        "allocations": [dict(r) for r in allocations],
        "expenses": [dict(r) | {"expense_label": EXPENSE_LABELS[r["expense_type"]]} for r in expenses],
        "lots": [dict(r) for r in lots],
    }


# --- списки для страниц операций -------------------------------------------------


def list_products(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT id, sku, name FROM products ORDER BY name")]


def list_marketplaces(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT id, code, name FROM marketplaces ORDER BY name")]


def list_purchases(conn: sqlite3.Connection) -> list[dict]:
    """Партии с текущим остатком (после всех списаний FIFO и возвратов)."""
    return [dict(r) for r in conn.execute(
        """
        SELECT p.id, p.purchase_date, pr.name AS product_name, p.qty, p.unit_cost,
               p.qty * p.unit_cost AS total,
               p.qty
                 - COALESCE((SELECT SUM(qty) FROM fifo_allocations WHERE purchase_id = p.id), 0)
                 + COALESCE((SELECT SUM(qty) FROM return_allocations WHERE purchase_id = p.id), 0)
                 AS qty_left
        FROM purchases p
        JOIN products pr ON pr.id = p.product_id
        ORDER BY p.purchase_date DESC, p.id DESC
        """
    )]


def list_sales(conn: sqlite3.Connection) -> list[dict]:
    """Продажи с выручкой, себестоимостью FIFO и возвращённым количеством."""
    return [dict(r) for r in conn.execute(
        """
        SELECT s.id, s.sale_date, pr.name AS product_name, m.name AS marketplace_name, s.external_id,
               s.qty, s.unit_price, s.qty * s.unit_price AS revenue,
               COALESCE((SELECT SUM(fa.qty * p.unit_cost)
                         FROM fifo_allocations fa JOIN purchases p ON p.id = fa.purchase_id
                         WHERE fa.sale_id = s.id), 0) AS cogs,
               COALESCE((SELECT SUM(r.qty) FROM returns r WHERE r.sale_id = s.id), 0) AS qty_returned
        FROM sales s
        JOIN products pr ON pr.id = s.product_id
        JOIN marketplaces m ON m.id = s.marketplace_id
        ORDER BY s.sale_date DESC, s.id DESC
        """
    )]
