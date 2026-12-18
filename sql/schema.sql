-- Схема БД управленческой аналитики (SQLite).
-- Соглашения:
--   * деньги — INTEGER в копейках (никаких float);
--   * даты — TEXT в формате ISO 'YYYY-MM-DD' (проверяется CHECK);
--   * количество — INTEGER > 0.
-- Скрипт идемпотентен (IF NOT EXISTS), применяется при старте приложения.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- Справочники
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS products (
    id   INTEGER PRIMARY KEY,
    sku  TEXT NOT NULL UNIQUE,          -- внутренний артикул
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS marketplaces (
    id   INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,          -- 'ozon', 'wb'
    name TEXT NOT NULL
);

-- Соответствие товара внешним ID на площадках.
-- У одного товара на площадке может быть несколько ID (например, offer_id и sku на Ozon),
-- но один внешний ID на площадке указывает ровно на один товар.
CREATE TABLE IF NOT EXISTS product_marketplace_ids (
    id             INTEGER PRIMARY KEY,
    product_id     INTEGER NOT NULL REFERENCES products(id),
    marketplace_id INTEGER NOT NULL REFERENCES marketplaces(id),
    external_id    TEXT    NOT NULL,
    UNIQUE (marketplace_id, external_id)
);
CREATE INDEX IF NOT EXISTS ix_pmi_product ON product_marketplace_ids(product_id, marketplace_id);

-- ---------------------------------------------------------------------------
-- Сырой слой: данные из API площадок как есть
-- ---------------------------------------------------------------------------

-- Повторная загрузка того же события не создаёт дубль (UNIQUE),
-- а изменение payload определяется по payload_hash и сбрасывает processed_at,
-- чтобы нормализация обработала событие заново.
CREATE TABLE IF NOT EXISTS raw_marketplace_events (
    id             INTEGER PRIMARY KEY,
    marketplace_id INTEGER NOT NULL REFERENCES marketplaces(id),
    event_type     TEXT    NOT NULL,    -- 'sale', 'return', 'expense', ...
    external_id    TEXT    NOT NULL,    -- ID операции на площадке
    event_date     TEXT,
    payload        TEXT    NOT NULL,    -- исходный JSON
    payload_hash   TEXT    NOT NULL,
    received_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    processed_at   TEXT,                -- NULL = ещё не нормализовано
    error          TEXT,                -- текст ошибки нормализации, если была
    UNIQUE (marketplace_id, event_type, external_id)
);
CREATE INDEX IF NOT EXISTS ix_raw_unprocessed
    ON raw_marketplace_events(marketplace_id, received_at)
    WHERE processed_at IS NULL;

-- ---------------------------------------------------------------------------
-- Операции
-- ---------------------------------------------------------------------------

-- Поступления (партии). Каждая строка — отдельная партия со своей ценой.
CREATE TABLE IF NOT EXISTS purchases (
    id            INTEGER PRIMARY KEY,
    product_id    INTEGER NOT NULL REFERENCES products(id),
    purchase_date TEXT    NOT NULL CHECK (date(purchase_date) IS purchase_date),
    qty           INTEGER NOT NULL CHECK (qty > 0),
    unit_cost     INTEGER NOT NULL CHECK (unit_cost >= 0),   -- копейки за единицу
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);
-- Порядок очереди FIFO: (product_id, purchase_date, id).
CREATE INDEX IF NOT EXISTS ix_purchases_fifo ON purchases(product_id, purchase_date, id);

-- Продажи. external_id = ID операции на площадке; NULL для ручного ввода
-- (в SQLite NULL не участвует в UNIQUE, поэтому ручные продажи не конфликтуют).
CREATE TABLE IF NOT EXISTS sales (
    id              INTEGER PRIMARY KEY,
    product_id      INTEGER NOT NULL REFERENCES products(id),
    marketplace_id  INTEGER NOT NULL REFERENCES marketplaces(id),
    sale_date       TEXT    NOT NULL CHECK (date(sale_date) IS sale_date),
    qty             INTEGER NOT NULL CHECK (qty > 0),
    unit_price      INTEGER NOT NULL CHECK (unit_price >= 0),  -- копейки за единицу
    external_id     TEXT,
    source_event_id INTEGER REFERENCES raw_marketplace_events(id),
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (marketplace_id, external_id)
);
-- Порядок списания FIFO: (product_id, sale_date, id).
CREATE INDEX IF NOT EXISTS ix_sales_fifo ON sales(product_id, sale_date, id);
-- Фильтр отчёта по периоду.
CREATE INDEX IF NOT EXISTS ix_sales_date ON sales(sale_date);

-- Возвраты покупателей по продаже. Возвращённый товар снова попадает в очередь FIFO
-- с даты возврата по себестоимости исходного списания; выручка сторнируется датой возврата.
CREATE TABLE IF NOT EXISTS returns (
    id              INTEGER PRIMARY KEY,
    sale_id         INTEGER NOT NULL REFERENCES sales(id),
    marketplace_id  INTEGER NOT NULL REFERENCES marketplaces(id),
    return_date     TEXT    NOT NULL CHECK (date(return_date) IS return_date),
    qty             INTEGER NOT NULL CHECK (qty > 0),
    external_id     TEXT,
    source_event_id INTEGER REFERENCES raw_marketplace_events(id),
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (marketplace_id, external_id)
);
CREATE INDEX IF NOT EXISTS ix_returns_sale ON returns(sale_id);

-- Расходы площадки по связке «площадка + товар».
-- Каждый вид расхода — отдельная строка с датой: так фильтр по периоду
-- работает по дате расхода, как в отчётах площадок.
CREATE TABLE IF NOT EXISTS expenses (
    id              INTEGER PRIMARY KEY,
    marketplace_id  INTEGER NOT NULL REFERENCES marketplaces(id),
    product_id      INTEGER NOT NULL REFERENCES products(id),
    expense_date    TEXT    NOT NULL CHECK (date(expense_date) IS expense_date),
    expense_type    TEXT    NOT NULL CHECK (expense_type IN ('commission', 'logistics', 'ads')),
    amount          INTEGER NOT NULL CHECK (amount >= 0),       -- копейки
    external_id     TEXT,
    source_event_id INTEGER REFERENCES raw_marketplace_events(id),
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (marketplace_id, external_id)
);
CREATE INDEX IF NOT EXISTS ix_expenses_date ON expenses(expense_date);
CREATE INDEX IF NOT EXISTS ix_expenses_pair ON expenses(product_id, marketplace_id);

-- ---------------------------------------------------------------------------
-- Расчётный слой
-- ---------------------------------------------------------------------------

-- Результат FIFO: сколько единиц какой продажи списано из какой партии.
-- Таблица целиком пересобирается по товару при любом изменении его
-- поступлений или продаж; вручную не редактируется.
-- Себестоимость строки = qty * purchases.unit_cost.
CREATE TABLE IF NOT EXISTS fifo_allocations (
    id          INTEGER PRIMARY KEY,
    sale_id     INTEGER NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    purchase_id INTEGER NOT NULL REFERENCES purchases(id) ON DELETE CASCADE,
    qty         INTEGER NOT NULL CHECK (qty > 0),
    UNIQUE (sale_id, purchase_id)
);
CREATE INDEX IF NOT EXISTS ix_fifo_purchase ON fifo_allocations(purchase_id);

-- Результат FIFO для возвратов: сколько возвращённых единиц и из какой исходной партии
-- (по ней берётся себестоимость). Пересобирается вместе с fifo_allocations.
CREATE TABLE IF NOT EXISTS return_allocations (
    id          INTEGER PRIMARY KEY,
    return_id   INTEGER NOT NULL REFERENCES returns(id) ON DELETE CASCADE,
    purchase_id INTEGER NOT NULL REFERENCES purchases(id) ON DELETE CASCADE,
    qty         INTEGER NOT NULL CHECK (qty > 0),
    UNIQUE (return_id, purchase_id)
);
CREATE INDEX IF NOT EXISTS ix_return_alloc_purchase ON return_allocations(purchase_id);
