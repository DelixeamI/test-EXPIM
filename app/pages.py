"""HTML-страницы: дашборд, продажи, поступления."""

import sqlite3
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from app import integrations
from app import report as rep
from app import services
from app.db import get_conn
from app.money import format_rub, to_kopecks
from app.services import ValidationError

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).resolve().parent / "templates")


def format_pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}".replace(".", ",") + " %"


def format_date(value: str | None) -> str:
    if not value:
        return ""
    year, month, day = value.split("-")
    return f"{day}.{month}.{year}"


templates.env.filters["rub"] = format_rub
templates.env.filters["pct"] = format_pct
templates.env.filters["ddmmyyyy"] = format_date


def _parse_id(value: str, field: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise ValidationError(f"Не выбрано поле «{field}»") from None


def _parse_qty(value: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise ValidationError(f"Количество: ожидается целое число, получено {value!r}") from None


def _parse_money(value: str, field: str) -> int:
    try:
        return to_kopecks(value)
    except ValueError:
        raise ValidationError(f"{field}: ожидается сумма в рублях, например 1500 или 1500,50") from None


# --- дашборд ------------------------------------------------------------------------


def _expenses_by_marketplace(report: rep.Report) -> list[dict]:
    """Расходы по площадкам и видам — для графика и таблицы под ним."""
    by_mp: dict[str, dict] = {}
    for row in report.rows:
        item = by_mp.setdefault(row.marketplace_name,
                                {"marketplace": row.marketplace_name, "commission": 0,
                                 "logistics": 0, "ads": 0, "total": 0})
        item["commission"] += row.figures.commission
        item["logistics"] += row.figures.logistics
        item["ads"] += row.figures.ads
        item["total"] += row.figures.expenses
    return [v for v in by_mp.values() if v["total"]]


@router.get("/")
def dashboard(request: Request, date_from: str = "", date_to: str = "", group: str = "pair",
              conn: sqlite3.Connection = Depends(get_conn)):
    error = None
    if group not in rep.GROUPINGS:
        group = "pair"
    try:
        report = rep.build_report(conn, date_from, date_to)
    except ValidationError as e:
        error = str(e)
        report = rep.build_report(conn)
    expenses = _expenses_by_marketplace(report)
    chart = {
        "labels": [e["marketplace"] for e in expenses],
        "datasets": [
            {"key": key, "label": label, "data": [e[key] / 100 for e in expenses]}
            for key, label in rep.EXPENSE_LABELS.items()
        ],
    }
    return templates.TemplateResponse(request, "dashboard.html", {
        "active": "dashboard",
        "report": report,
        "rows": rep.group_rows(report.rows, group),
        "group": group,
        "groupings": rep.GROUPINGS,
        "error": error,
        # Период, по которому построен отчёт (для детализации)...
        "date_from": report.date_from or "",
        "date_to": report.date_to or "",
        # ...и то, что ввёл пользователь: при ошибке поля фильтра не очищаются.
        "input_from": date_from if error else report.date_from or "",
        "input_to": date_to if error else report.date_to or "",
        "expenses": expenses,
        "expense_labels": rep.EXPENSE_LABELS,
        "chart": chart,
    }, status_code=400 if error else 200)


# --- поступления ----------------------------------------------------------------------


def _purchases_page(request, conn, error=None, form=None, added=None):
    return templates.TemplateResponse(request, "purchases.html", {
        "active": "purchases",
        "products": rep.list_products(conn),
        "purchases": rep.list_purchases(conn),
        "error": error,
        "form": form or {},
        "added": added,
    }, status_code=400 if error else 200)


@router.get("/purchases")
def purchases_page(request: Request, added: int | None = None,
                   conn: sqlite3.Connection = Depends(get_conn)):
    return _purchases_page(request, conn, added=added)


@router.post("/purchases")
def purchases_add(request: Request, product_id: str = Form(""), purchase_date: str = Form(""),
                  qty: str = Form(""), unit_cost: str = Form(""),
                  conn: sqlite3.Connection = Depends(get_conn)):
    form = {"product_id": product_id, "purchase_date": purchase_date, "qty": qty, "unit_cost": unit_cost}
    try:
        new_id = services.add_purchase(
            conn, _parse_id(product_id, "Товар"), purchase_date, _parse_qty(qty),
            _parse_money(unit_cost, "Цена закупки"),
        )
    except ValidationError as e:
        return _purchases_page(request, conn, error=str(e), form=form)
    return RedirectResponse(f"/purchases?added={new_id}", status_code=303)


# --- продажи --------------------------------------------------------------------------


def _sales_page(request, conn, error=None, form=None, added=None):
    return templates.TemplateResponse(request, "sales.html", {
        "active": "sales",
        "products": rep.list_products(conn),
        "marketplaces": rep.list_marketplaces(conn),
        "sales": rep.list_sales(conn),
        "error": error,
        "form": form or {},
        "added": added,
    }, status_code=400 if error else 200)


@router.get("/sales")
def sales_page(request: Request, added: int | None = None,
               conn: sqlite3.Connection = Depends(get_conn)):
    return _sales_page(request, conn, added=added)


@router.post("/sales")
def sales_add(request: Request, product_id: str = Form(""), marketplace_id: str = Form(""),
              sale_date: str = Form(""), qty: str = Form(""), unit_price: str = Form(""),
              conn: sqlite3.Connection = Depends(get_conn)):
    form = {"product_id": product_id, "marketplace_id": marketplace_id, "sale_date": sale_date,
            "qty": qty, "unit_price": unit_price}
    try:
        new_id = services.add_sale(
            conn, _parse_id(product_id, "Товар"), _parse_id(marketplace_id, "Площадка"), sale_date,
            _parse_qty(qty), _parse_money(unit_price, "Цена продажи"),
        )
    except ValidationError as e:
        return _sales_page(request, conn, error=str(e), form=form)
    return RedirectResponse(f"/sales?added={new_id}", status_code=303)


# --- интеграции (имитация API площадок) ------------------------------------------------

_STAT_KEYS = ("new", "changed", "unchanged", "processed", "errors")


@router.get("/integrations")
def integrations_page(request: Request, batch: str = "", new: int | None = None, changed: int = 0,
                      unchanged: int = 0, processed: int = 0, errors: int = 0, error: str = "",
                      conn: sqlite3.Connection = Depends(get_conn)):
    stats = None
    if new is not None:
        stats = {"batch": batch, "new": new, "changed": changed, "unchanged": unchanged,
                 "processed": processed, "errors": errors}
    return templates.TemplateResponse(request, "integrations.html", {
        "active": "integrations",
        "batches": integrations.list_batches(),
        "events": integrations.raw_events(conn),
        "external_ids": integrations.external_ids(conn),
        "stats": stats,
        "error": error or None,
    })


@router.post("/integrations/import")
def integrations_import(batch: str = Form(""), conn: sqlite3.Connection = Depends(get_conn)):
    try:
        stats = integrations.import_batch(conn, batch)
    except ValidationError as e:
        return RedirectResponse(f"/integrations?{urlencode({'error': str(e)})}", status_code=303)
    query = urlencode({"batch": batch, **{k: stats[k] for k in _STAT_KEYS}})
    return RedirectResponse(f"/integrations?{query}", status_code=303)
