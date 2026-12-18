"""JSON API. Суммы в копейках."""

import sqlite3

from fastapi import APIRouter, Depends, HTTPException

from app.db import get_conn
from app.report import build_report, details
from app.services import ValidationError

router = APIRouter(prefix="/api")


@router.get("/report")
def report(date_from: str = "", date_to: str = "", conn: sqlite3.Connection = Depends(get_conn)):
    try:
        return build_report(conn, date_from, date_to).to_dict()
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/details")
def report_details(date_from: str = "", date_to: str = "", product_id: int | None = None,
                   marketplace_id: int | None = None, conn: sqlite3.Connection = Depends(get_conn)):
    """Из каких операций сложились показатели: продажи, списания FIFO, расходы, партии в остатке."""
    try:
        return details(conn, date_from, date_to, product_id, marketplace_id)
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
