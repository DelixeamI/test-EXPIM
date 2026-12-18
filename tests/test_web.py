"""Smoke-тесты веб-слоя: приложение стартует на чистой БД, формы пересчитывают показатели."""

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "test.db"))
    with TestClient(app) as c:  # запускает lifespan: схема + seed
        yield c


def ids(client):
    report = client.get("/api/report").json()
    products = {r["sku"]: r["product_id"] for r in report["stock"]}
    marketplaces = {r["marketplace_code"]: r["marketplace_id"] for r in report["rows"]}
    return products, marketplaces


def test_pages_render(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "1 610 ₽" in page.text      # прибыль
    assert "23,3 %" in page.text             # маржинальность
    assert "2 800 ₽" in page.text       # остатки
    assert client.get("/sales").status_code == 200
    assert client.get("/purchases").status_code == 200


def test_dashboard_groupings(client):
    page = client.get("/", params={"group": "product"})
    assert page.status_code == 200
    assert "850 ₽" in page.text          # прибыль Товара А на обеих площадках: 650 + 200
    page = client.get("/", params={"group": "marketplace"})
    assert "1 410 ₽" in page.text   # прибыль Ozon: 650 + 760
    assert client.get("/", params={"group": "bogus"}).status_code == 200  # неизвестный разрез → по умолчанию


def test_api_report_matches_reference(client):
    total = client.get("/api/report").json()["total"]
    assert (total["revenue"], total["cogs"], total["expenses"], total["profit"]) == (690000, 400000, 129000, 161000)


def test_sale_form_rejects_oversell_and_keeps_report(client):
    products, marketplaces = ids(client)
    resp = client.post("/sales", data={
        "product_id": products["B"], "marketplace_id": marketplaces["ozon"],
        "sale_date": "2026-12-08", "qty": "4", "unit_price": "1200",
    })
    assert resp.status_code == 400
    assert "Товар Б: продажа 08.12.2026 на 4 шт., на эту дату доступно 3 шт." in resp.text
    assert client.get("/api/report").json()["total"]["profit"] == 161000


def test_backdated_purchase_form_recalculates_report(client):
    products, _ = ids(client)
    resp = client.post("/purchases", data={
        "product_id": products["A"], "purchase_date": "2026-11-30", "qty": "2", "unit_cost": "500",
    }, follow_redirects=False)
    assert resp.status_code == 303

    total = client.get("/api/report").json()["total"]
    assert total["cogs"] == 300000      # было 4000 ₽, стало А/Ozon 1000 + А/WB 800 + Б/Ozon 1200
    assert total["profit"] == 261000    # 6900 − 3000 − 1290


def test_integrations_page_imports_batch(client):
    assert client.get("/integrations").status_code == 200
    resp = client.post("/integrations/import", data={"batch": "batch_1"})
    assert resp.status_code == 200
    assert "новых событий 5" in resp.text
    assert "OZ-X-9999" in resp.text  # ошибка сопоставления видна в таблице сырых событий
    assert client.get("/api/report").json()["total"]["profit"] == 155500


@pytest.mark.parametrize("field, value", [
    ("unit_price", "Infinity"),
    ("unit_price", "NaN"),
    ("unit_price", "1" + "0" * 25),
    ("qty", "9" * 25),
    ("qty", "9" * 5000),
])
def test_extreme_form_values_return_400_not_500(client, field, value):
    products, marketplaces = ids(client)
    sale = {"product_id": products["B"], "marketplace_id": marketplaces["ozon"],
            "sale_date": "2026-12-08", "qty": "1", "unit_price": "1200", field: value}
    assert client.post("/sales", data=sale).status_code == 400

    purchase = {"product_id": products["B"], "purchase_date": "2026-12-08", "qty": "1", "unit_cost": "600"}
    purchase["unit_cost" if field == "unit_price" else "qty"] = value
    assert client.post("/purchases", data=purchase).status_code == 400

    assert client.get("/api/report").json()["total"]["profit"] == 161000


def test_bad_period_returns_error_and_keeps_entered_dates(client):
    assert client.get("/api/report", params={"date_from": "2026-12-07", "date_to": "2026-12-05"}).status_code == 400
    page = client.get("/", params={"date_from": "2026-12-07", "date_to": "2026-12-05"})
    assert page.status_code == 400
    assert "Дата начала периода позже даты окончания" in page.text
    assert 'name="date_from" value="2026-12-07"' in page.text
    assert 'name="date_to" value="2026-12-05"' in page.text
