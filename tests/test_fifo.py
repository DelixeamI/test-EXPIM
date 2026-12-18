"""Модуль FIFO без БД. Суммы в копейках."""

import random

import pytest

from app.fifo import (Allocation, InsufficientStockError, InvalidReturnError, Lot, ReturnAllocation,
                      ReturnLine, SaleLine, allocate)

R = 100  # копеек в рубле

# Товар А из задания.
LOT_1 = Lot(id=1, date="2026-12-01", qty=1, unit_cost=800 * R)
LOT_2 = Lot(id=2, date="2026-12-03", qty=3, unit_cost=1000 * R)
SALE_OZON = SaleLine(id=10, date="2026-12-05", qty=2)
SALE_WB = SaleLine(id=11, date="2026-12-06", qty=1)


def cost_by_sale(result):
    totals = {}
    for a in result.allocations:
        totals[a.sale_id] = totals.get(a.sale_id, 0) + a.cost
    return totals


def test_reference_allocation_product_a():
    result = allocate([LOT_1, LOT_2], [SALE_OZON, SALE_WB])

    assert result.allocations == [
        Allocation(sale_id=10, lot_id=1, qty=1, unit_cost=800 * R),
        Allocation(sale_id=10, lot_id=2, qty=1, unit_cost=1000 * R),
        Allocation(sale_id=11, lot_id=2, qty=1, unit_cost=1000 * R),
    ]
    assert cost_by_sale(result) == {10: 1800 * R, 11: 1000 * R}
    assert result.remaining == {1: 0, 2: 1}


def test_result_does_not_depend_on_input_order():
    lots = [LOT_1, LOT_2, Lot(3, "2026-12-03", 2, 900 * R)]
    sales = [SALE_OZON, SALE_WB, SaleLine(12, "2026-12-06", 2)]
    expected = allocate(lots, sales)

    rng = random.Random(42)
    for _ in range(20):
        rng.shuffle(lots)
        rng.shuffle(sales)
        assert allocate(lots, sales) == expected


def test_lot_received_after_sale_date_is_not_used():
    # На 02.12 пришла только 1 шт. (партия 03.12 ещё не поступила).
    with pytest.raises(InsufficientStockError) as exc:
        allocate([LOT_1, LOT_2], [SaleLine(20, "2026-12-02", 2)], product_name="Товар А")

    assert exc.value.available == 1
    assert str(exc.value) == "Товар А: продажа 02.12.2026 на 2 шт., на эту дату доступно 1 шт."


def test_lot_received_on_sale_date_is_available():
    result = allocate([LOT_2], [SaleLine(21, "2026-12-03", 3)])
    assert cost_by_sale(result) == {21: 3000 * R}
    assert result.remaining == {2: 0}


def test_return_puts_last_taken_units_back_at_original_cost():
    # Ozon 05.12 списала партию 01.12 (800) и 03.12 (1000); возврат 1 шт. отменяет последнюю — 1000.
    ret = ReturnLine(id=30, sale_id=10, date="2026-12-09", qty=1)
    result = allocate([LOT_1, LOT_2], [SALE_OZON, SALE_WB], [ret])

    assert result.return_allocations == [ReturnAllocation(return_id=30, lot_id=2, qty=1, unit_cost=1000 * R)]
    assert result.remaining == {1: 0, 2: 2}


def test_returned_unit_is_sold_again_after_return_date():
    # Остаток 03.12 (1 шт.) идёт первым, вернувшаяся 09.12 единица — за ним.
    ret = ReturnLine(30, 10, "2026-12-09", 1)
    resale = SaleLine(12, "2026-12-10", 2)
    result = allocate([LOT_1, LOT_2], [SALE_OZON, SALE_WB, resale], [ret])

    assert [a for a in result.allocations if a.sale_id == 12] == [Allocation(12, 2, 2, 1000 * R)]
    assert result.remaining == {1: 0, 2: 0}

    # В день возврата вернувшаяся единица ещё недоступна.
    with pytest.raises(InsufficientStockError):
        allocate([LOT_1, LOT_2], [SALE_OZON, SALE_WB, SaleLine(13, "2026-12-09", 2)], [ret])


@pytest.mark.parametrize("ret, message", [
    (ReturnLine(31, 10, "2026-12-04", 1), "дата раньше продажи 05.12.2026"),
    (ReturnLine(32, 10, "2026-12-09", 3), "по продаже 05.12.2026 осталось невозвращённых 2 шт."),
])
def test_invalid_returns_are_rejected(ret, message):
    with pytest.raises(InvalidReturnError, match=message):
        allocate([LOT_1, LOT_2], [SALE_OZON, SALE_WB], [ret])


def test_two_returns_cannot_exceed_sold_quantity():
    returns = [ReturnLine(33, 10, "2026-12-08", 1), ReturnLine(34, 10, "2026-12-09", 2)]
    with pytest.raises(InvalidReturnError, match="осталось невозвращённых 1 шт."):
        allocate([LOT_1, LOT_2], [SALE_OZON, SALE_WB], returns)


def test_earlier_sales_reduce_stock_for_later_sales():
    # 4 шт. на складе, первые продажи забирают 3, на последнюю остаётся 1.
    with pytest.raises(InsufficientStockError) as exc:
        allocate([LOT_1, LOT_2], [SALE_OZON, SALE_WB, SaleLine(22, "2026-12-07", 2)])
    assert exc.value.sale.id == 22
    assert exc.value.available == 1
