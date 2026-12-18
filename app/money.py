"""Перевод денег между рублями (ввод и отображение) и копейками (хранение и расчёт)."""

from decimal import Decimal, InvalidOperation


def to_kopecks(value: int | float | str | Decimal) -> int:
    """Рубли -> копейки без потери точности. Больше двух знаков после запятой — ошибка."""
    try:
        amount = Decimal(str(value).replace(",", ".").replace(" ", "")) * 100
    except InvalidOperation:
        raise ValueError(f"Некорректная сумма: {value!r}") from None
    if not amount.is_finite():  # Infinity, NaN
        raise ValueError(f"Некорректная сумма: {value!r}")
    if amount != amount.to_integral_value():
        raise ValueError(f"Сумма {value} содержит больше двух знаков после запятой")
    return int(amount)


def to_rubles(kopecks: int) -> Decimal:
    return Decimal(kopecks) / 100


def format_rub(kopecks: int) -> str:
    """12345678 -> '123 456,78 ₽'; копейки показываются, только если они есть."""
    sign = "−" if kopecks < 0 else ""
    rubles, kop = divmod(abs(kopecks), 100)
    text = f"{rubles:,}".replace(",", " ")
    if kop:
        text += f",{kop:02d}"
    return f"{sign}{text} ₽"
