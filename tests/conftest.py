from types import SimpleNamespace

import pytest

from app.db import connect, init_db
from app.seed import seed_if_empty


@pytest.fixture
def conn():
    """Чистая БД в памяти с эталонными данными из data/seed.json."""
    c = connect(":memory:")
    init_db(c)
    seed_if_empty(c)
    yield c
    c.close()


@pytest.fixture
def ids(conn):
    """id товаров и площадок по артикулу и коду: ids.A, ids.B, ids.ozon, ids.wb."""
    values = {r["sku"]: r["id"] for r in conn.execute("SELECT id, sku FROM products")}
    values.update({r["code"]: r["id"] for r in conn.execute("SELECT id, code FROM marketplaces")})
    return SimpleNamespace(**values)
