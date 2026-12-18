"""FIFO-списание себестоимости.

Чистые функции без доступа к БД: на вход партии, продажи и возвраты одного товара,
на выход списания по партиям, себестоимость возвратов и остатки. Результат зависит
только от данных, а не от порядка их передачи.

Правила:
  * операции обрабатываются по дате; в один день — сначала поступления, затем продажи,
    затем возвраты; внутри одного вида — по id;
  * продажа берёт единицы из начала очереди; в очереди только то, что поступило
    не позже даты продажи (партия, пришедшая в день продажи, доступна в этот день);
  * если доступного остатка не хватает — InsufficientStockError;
  * возврат отменяет последние списанные единицы своей продажи и возвращает их
    в конец очереди с датой возврата по себестоимости исходной партии
    (доступны для продаж со следующего дня);
  * возврат раньше продажи или больше невозвращённого количества — InvalidReturnError.
"""

import bisect
from dataclasses import dataclass


@dataclass(frozen=True)
class Lot:
    id: int
    date: str  # ISO YYYY-MM-DD
    qty: int
    unit_cost: int  # копейки за единицу


@dataclass(frozen=True)
class SaleLine:
    id: int
    date: str  # ISO YYYY-MM-DD
    qty: int


@dataclass(frozen=True)
class ReturnLine:
    id: int
    sale_id: int
    date: str  # ISO YYYY-MM-DD
    qty: int


@dataclass(frozen=True)
class Allocation:
    """Продажа sale_id списала qty единиц партии lot_id."""

    sale_id: int
    lot_id: int
    qty: int
    unit_cost: int  # копейки за единицу

    @property
    def cost(self) -> int:
        return self.qty * self.unit_cost


@dataclass(frozen=True)
class ReturnAllocation:
    """Возврат return_id вернул на склад qty единиц, исходно списанных из партии lot_id."""

    return_id: int
    lot_id: int
    qty: int
    unit_cost: int

    @property
    def cost(self) -> int:
        return self.qty * self.unit_cost


@dataclass(frozen=True)
class FifoResult:
    allocations: list[Allocation]
    return_allocations: list[ReturnAllocation]
    remaining: dict[int, int]  # lot_id -> остаток в штуках после всех операций


def _ddmmyyyy(iso: str) -> str:
    year, month, day = iso.split("-")
    return f"{day}.{month}.{year}"


class InsufficientStockError(ValueError):
    """Продажа больше остатка, доступного на дату продажи."""

    def __init__(self, sale: SaleLine, available: int, product_name: str = ""):
        self.sale = sale
        self.available = available
        prefix = f"{product_name}: " if product_name else ""
        super().__init__(
            f"{prefix}продажа {_ddmmyyyy(sale.date)} на {sale.qty} шт., "
            f"на эту дату доступно {available} шт."
        )


class InvalidReturnError(ValueError):
    """Возврат не соответствует продаже."""

    def __init__(self, ret: ReturnLine, message: str, product_name: str = ""):
        self.ret = ret
        prefix = f"{product_name}: " if product_name else ""
        super().__init__(f"{prefix}возврат {_ddmmyyyy(ret.date)} на {ret.qty} шт.: {message}")


def _merge(items: list, key, make) -> list:
    """Склеивает строки с одинаковым ключом (сумма qty), сохраняя порядок первого появления."""
    merged: dict = {}
    for item in items:
        k = key(item)
        merged[k] = merged.get(k, 0) + item.qty
    return [make(k, qty) for k, qty in merged.items()]


def allocate(lots: list[Lot], sales: list[SaleLine], returns: list[ReturnLine] = (),
             product_name: str = "") -> FifoResult:
    """Списывает продажи и учитывает возвраты одного товара в порядке FIFO."""
    sales_by_id = {s.id: s for s in sales}
    events = sorted(
        [((lot.date, 0, lot.id), lot) for lot in lots]
        + [((s.date, 1, s.id), s) for s in sales]
        + [((r.date, 2, r.id), r) for r in returns],
        key=lambda e: e[0],
    )

    # Очередь FIFO: [ключ порядка, id исходной партии, цена, остаток], отсортирована по ключу.
    queue: list[list] = []
    remaining = {lot.id: 0 for lot in lots}
    taken: dict[int, list[list]] = {}  # sale_id -> [[lot_id, цена, ещё не возвращено], ...]
    returned: dict[int, int] = {}  # sale_id -> возвращено штук
    allocations: list[Allocation] = []
    return_allocations: list[ReturnAllocation] = []

    for (date, kind, item_id), item in events:
        if kind == 0:  # поступление
            bisect.insort(queue, [(date, 0, item_id, 0), item.id, item.unit_cost, item.qty])
            remaining[item.id] += item.qty

        elif kind == 1:  # продажа
            available = sum(entry[3] for entry in queue)
            if available < item.qty:
                raise InsufficientStockError(item, available, product_name)
            need = item.qty
            parts = []
            for entry in queue:
                if need == 0:
                    break
                take = min(need, entry[3])
                if take == 0:
                    continue
                entry[3] -= take
                need -= take
                remaining[entry[1]] -= take
                parts.append([entry[1], entry[2], take])
                allocations.append(Allocation(item.id, entry[1], take, entry[2]))
            queue = [entry for entry in queue if entry[3] > 0]
            taken[item.id] = parts

        else:  # возврат
            sale = sales_by_id.get(item.sale_id)
            if sale is None:
                raise InvalidReturnError(item, "продажа не найдена", product_name)
            if sale.date > item.date:
                raise InvalidReturnError(
                    item, f"дата раньше продажи {_ddmmyyyy(sale.date)}", product_name)
            left = sale.qty - returned.get(sale.id, 0)
            if item.qty > left:
                raise InvalidReturnError(
                    item, f"по продаже {_ddmmyyyy(sale.date)} осталось невозвращённых {left} шт.",
                    product_name)
            returned[sale.id] = returned.get(sale.id, 0) + item.qty

            # Отменяем последние списанные единицы продажи.
            need = item.qty
            seq = 0
            for part in reversed(taken[sale.id]):
                if need == 0:
                    break
                back = min(need, part[2])
                if back == 0:
                    continue
                part[2] -= back
                need -= back
                remaining[part[0]] += back
                return_allocations.append(ReturnAllocation(item.id, part[0], back, part[1]))
                bisect.insort(queue, [(date, 1, item_id, seq), part[0], part[1], back])
                seq += 1

    return FifoResult(
        allocations=_merge(allocations, lambda a: (a.sale_id, a.lot_id, a.unit_cost),
                           lambda k, qty: Allocation(k[0], k[1], qty, k[2])),
        return_allocations=_merge(return_allocations, lambda a: (a.return_id, a.lot_id, a.unit_cost),
                                  lambda k, qty: ReturnAllocation(k[0], k[1], qty, k[2])),
        remaining=remaining,
    )
