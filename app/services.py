"""Сервисный слой: единственная точка записи операций.

Каждое изменение поступлений, продаж или возвратов товара выполняется в одной
транзакции с полным пересчётом FIFO по этому товару. Если пересчёт находит
нехватку остатка или некорректный возврат, транзакция откатывается и ничего
не сохраняется.

Операции площадок записываются через upsert по (площадка, внешний ID операции):
повторная загрузка не создаёт дублей, а изменённая задним числом операция
обновляется и пересчитывает FIFO.

Суммы на входе — в копейках (int).
"""

import sqlite3
from datetime import date
from typing import Callable

from app.fifo import InsufficientStockError, InvalidReturnError, Lot, ReturnLine, SaleLine, allocate

EXPENSE_TYPES = ("commission", "logistics", "ads")

# Верхние границы ввода. Защищают от опечаток и от переполнения INTEGER в SQLite
# (qty × цена ≤ 10^6 × 10^12 = 10^18 < 2^63).
MAX_QTY = 1_000_000
MAX_AMOUNT = 10**12  # копеек = 10 млрд ₽


class ValidationError(ValueError):
    """Ошибка входных данных; текст показывается пользователю."""


# --- проверки входных данных -------------------------------------------------


def parse_date(value: str) -> str:
    """Проверяет дату и возвращает её в формате ISO YYYY-MM-DD."""
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValidationError(f"Некорректная дата: {value!r}, ожидается ГГГГ-ММ-ДД") from None


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _qty(value) -> int:
    if not _is_int(value) or not 1 <= value <= MAX_QTY:
        raise ValidationError(
            f"Количество: ожидается целое число от 1 до {MAX_QTY:_}, получено {value!r}".replace("_", " ")
        )
    return value


def _amount(value, field: str) -> int:
    """Сумма в копейках; в сообщении граница показана в рублях."""
    if not _is_int(value) or not 0 <= value <= MAX_AMOUNT:
        raise ValidationError(f"{field}: ожидается сумма от 0 до {MAX_AMOUNT // 100:_} ₽".replace("_", " "))
    return value


def _product_name(conn: sqlite3.Connection, product_id: int) -> str:
    row = conn.execute("SELECT name FROM products WHERE id = ?", (product_id,)).fetchone()
    if row is None:
        raise ValidationError(f"Товар с id={product_id} не найден")
    return row["name"]


def _check_marketplace(conn: sqlite3.Connection, marketplace_id: int) -> None:
    if conn.execute("SELECT 1 FROM marketplaces WHERE id = ?", (marketplace_id,)).fetchone() is None:
        raise ValidationError(f"Площадка с id={marketplace_id} не найдена")


def resolve_product(conn: sqlite3.Connection, marketplace_id: int, external_id: str) -> int:
    """Внутренний товар по его ID на площадке (таблица product_marketplace_ids)."""
    row = conn.execute(
        "SELECT product_id FROM product_marketplace_ids WHERE marketplace_id = ? AND external_id = ?",
        (marketplace_id, external_id),
    ).fetchone()
    if row is None:
        raise ValidationError(f"Товар площадки {external_id!r} не сопоставлен с товаром системы")
    return row["product_id"]


# --- пересчёт FIFO ------------------------------------------------------------


def recalc_product(conn: sqlite3.Connection, product_id: int) -> None:
    """Пересобирает списания FIFO товара с нуля. Транзакцией управляет вызывающий код."""
    name = _product_name(conn, product_id)
    lots = [
        Lot(r["id"], r["purchase_date"], r["qty"], r["unit_cost"])
        for r in conn.execute(
            "SELECT id, purchase_date, qty, unit_cost FROM purchases WHERE product_id = ?",
            (product_id,),
        )
    ]
    sales = [
        SaleLine(r["id"], r["sale_date"], r["qty"])
        for r in conn.execute(
            "SELECT id, sale_date, qty FROM sales WHERE product_id = ?", (product_id,)
        )
    ]
    returns = [
        ReturnLine(r["id"], r["sale_id"], r["return_date"], r["qty"])
        for r in conn.execute(
            "SELECT r.id, r.sale_id, r.return_date, r.qty FROM returns r "
            "JOIN sales s ON s.id = r.sale_id WHERE s.product_id = ?",
            (product_id,),
        )
    ]
    result = allocate(lots, sales, returns, product_name=name)

    conn.execute(
        "DELETE FROM fifo_allocations WHERE sale_id IN (SELECT id FROM sales WHERE product_id = ?)",
        (product_id,),
    )
    conn.execute(
        "DELETE FROM return_allocations WHERE return_id IN "
        "(SELECT r.id FROM returns r JOIN sales s ON s.id = r.sale_id WHERE s.product_id = ?)",
        (product_id,),
    )
    conn.executemany(
        "INSERT INTO fifo_allocations (sale_id, purchase_id, qty) VALUES (?, ?, ?)",
        [(a.sale_id, a.lot_id, a.qty) for a in result.allocations],
    )
    conn.executemany(
        "INSERT INTO return_allocations (return_id, purchase_id, qty) VALUES (?, ?, ?)",
        [(a.return_id, a.lot_id, a.qty) for a in result.return_allocations],
    )


def _write_and_recalc(conn: sqlite3.Connection, write: Callable[[], int], product_ids: list[int],
                      is_sale: bool = False) -> int:
    """Выполняет запись и пересчёт FIFO затронутых товаров в одной транзакции.

    write() делает INSERT или UPDATE и возвращает id записанной строки.
    """
    row_id = None
    try:
        with conn:  # commit при успехе, rollback при исключении
            row_id = write()
            for product_id in dict.fromkeys(product_ids):
                recalc_product(conn, product_id)
    except InsufficientStockError as e:
        if is_sale and row_id is not None and e.sale.id != row_id:
            # Записанная продажа задним числом забрала остаток у уже проведённой продажи.
            raise ValidationError(
                f"Продажа не сохранена: она забирает остаток у уже проведённой продажи. {e}"
            ) from e
        raise ValidationError(str(e)) from e
    except InvalidReturnError as e:
        raise ValidationError(str(e)) from e
    except sqlite3.IntegrityError as e:
        raise ValidationError(f"Нарушено ограничение БД: {e}") from e
    return row_id


def _find_by_external_id(conn: sqlite3.Connection, table: str, marketplace_id: int,
                         external_id: str) -> sqlite3.Row | None:
    return conn.execute(
        f"SELECT * FROM {table} WHERE marketplace_id = ? AND external_id = ?",
        (marketplace_id, external_id),
    ).fetchone()


# --- поступления ----------------------------------------------------------------


def add_purchase(conn: sqlite3.Connection, product_id: int, purchase_date: str,
                 qty: int, unit_cost: int) -> int:
    _product_name(conn, product_id)
    params = (product_id, parse_date(purchase_date), _qty(qty), _amount(unit_cost, "Цена закупки"))
    return _write_and_recalc(
        conn,
        lambda: conn.execute(
            "INSERT INTO purchases (product_id, purchase_date, qty, unit_cost) VALUES (?, ?, ?, ?)",
            params,
        ).lastrowid,
        [product_id],
    )


# --- продажи ------------------------------------------------------------------------


def add_sale(conn: sqlite3.Connection, product_id: int, marketplace_id: int, sale_date: str,
             qty: int, unit_price: int, external_id: str | None = None,
             source_event_id: int | None = None) -> int:
    _product_name(conn, product_id)
    _check_marketplace(conn, marketplace_id)
    params = (product_id, marketplace_id, parse_date(sale_date), _qty(qty),
              _amount(unit_price, "Цена продажи"), external_id, source_event_id)
    return _write_and_recalc(
        conn,
        lambda: conn.execute(
            "INSERT INTO sales (product_id, marketplace_id, sale_date, qty, unit_price, external_id, "
            "source_event_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            params,
        ).lastrowid,
        [product_id],
        is_sale=True,
    )


def upsert_sale(conn: sqlite3.Connection, marketplace_id: int, external_id: str, product_id: int,
                sale_date: str, qty: int, unit_price: int,
                source_event_id: int | None = None) -> tuple[int, bool]:
    """Создаёт продажу или обновляет существующую с тем же внешним ID. Возвращает (id, создана ли)."""
    existing = _find_by_external_id(conn, "sales", marketplace_id, external_id)
    if existing is None:
        return add_sale(conn, product_id, marketplace_id, sale_date, qty, unit_price,
                        external_id, source_event_id), True

    _product_name(conn, product_id)
    params = (product_id, parse_date(sale_date), _qty(qty), _amount(unit_price, "Цена продажи"),
              source_event_id, existing["id"])

    def write() -> int:
        conn.execute(
            "UPDATE sales SET product_id = ?, sale_date = ?, qty = ?, unit_price = ?, source_event_id = ? "
            "WHERE id = ?",
            params,
        )
        return existing["id"]

    # Если у операции сменился товар, пересчитываются оба товара.
    _write_and_recalc(conn, write, [existing["product_id"], product_id], is_sale=True)
    return existing["id"], False


# --- возвраты ------------------------------------------------------------------------


def add_return(conn: sqlite3.Connection, sale_id: int, return_date: str, qty: int,
               external_id: str | None = None, source_event_id: int | None = None) -> int:
    sale = conn.execute("SELECT product_id, marketplace_id FROM sales WHERE id = ?", (sale_id,)).fetchone()
    if sale is None:
        raise ValidationError(f"Продажа с id={sale_id} не найдена")
    params = (sale_id, sale["marketplace_id"], parse_date(return_date), _qty(qty), external_id, source_event_id)
    return _write_and_recalc(
        conn,
        lambda: conn.execute(
            "INSERT INTO returns (sale_id, marketplace_id, return_date, qty, external_id, source_event_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            params,
        ).lastrowid,
        [sale["product_id"]],
    )


def upsert_return(conn: sqlite3.Connection, marketplace_id: int, external_id: str,
                  sale_external_id: str, return_date: str, qty: int,
                  source_event_id: int | None = None) -> tuple[int, bool]:
    """Возврат по внешнему ID продажи. Возвращает (id, создан ли)."""
    sale = _find_by_external_id(conn, "sales", marketplace_id, sale_external_id)
    if sale is None:
        raise ValidationError(f"Продажа {sale_external_id!r} для возврата не найдена")

    existing = _find_by_external_id(conn, "returns", marketplace_id, external_id)
    if existing is None:
        return add_return(conn, sale["id"], return_date, qty, external_id, source_event_id), True

    old_sale = conn.execute("SELECT product_id FROM sales WHERE id = ?", (existing["sale_id"],)).fetchone()
    params = (sale["id"], parse_date(return_date), _qty(qty), source_event_id, existing["id"])

    def write() -> int:
        conn.execute(
            "UPDATE returns SET sale_id = ?, return_date = ?, qty = ?, source_event_id = ? WHERE id = ?",
            params,
        )
        return existing["id"]

    _write_and_recalc(conn, write, [old_sale["product_id"], sale["product_id"]])
    return existing["id"], False


# --- расходы ---------------------------------------------------------------------------


def _expense_params(conn, product_id, marketplace_id, expense_date, expense_type, amount):
    _product_name(conn, product_id)
    _check_marketplace(conn, marketplace_id)
    if expense_type not in EXPENSE_TYPES:
        raise ValidationError(f"Неизвестный вид расхода: {expense_type!r}")
    return (product_id, marketplace_id, parse_date(expense_date), expense_type,
            _amount(amount, "Сумма расхода"))


def add_expense(conn: sqlite3.Connection, product_id: int, marketplace_id: int, expense_date: str,
                expense_type: str, amount: int, external_id: str | None = None,
                source_event_id: int | None = None) -> int:
    """Расходы не влияют на FIFO, поэтому пересчёт не нужен."""
    params = _expense_params(conn, product_id, marketplace_id, expense_date, expense_type, amount)
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO expenses (product_id, marketplace_id, expense_date, expense_type, amount, "
                "external_id, source_event_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (*params, external_id, source_event_id),
            )
    except sqlite3.IntegrityError as e:
        raise ValidationError(f"Нарушено ограничение БД: {e}") from e
    return cur.lastrowid


def upsert_expense(conn: sqlite3.Connection, marketplace_id: int, external_id: str, product_id: int,
                   expense_date: str, expense_type: str, amount: int,
                   source_event_id: int | None = None) -> tuple[int, bool]:
    """Создаёт расход или обновляет существующий с тем же внешним ID. Возвращает (id, создан ли)."""
    existing = _find_by_external_id(conn, "expenses", marketplace_id, external_id)
    if existing is None:
        return add_expense(conn, product_id, marketplace_id, expense_date, expense_type, amount,
                           external_id, source_event_id), True
    params = _expense_params(conn, product_id, marketplace_id, expense_date, expense_type, amount)
    with conn:
        conn.execute(
            "UPDATE expenses SET product_id = ?, marketplace_id = ?, expense_date = ?, expense_type = ?, "
            "amount = ?, source_event_id = ? WHERE id = ?",
            (*params, source_event_id, existing["id"]),
        )
    return existing["id"], False
