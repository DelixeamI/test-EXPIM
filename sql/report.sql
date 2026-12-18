-- Отчёт «товар × площадка» за период. Используется в app/report.py.
-- Параметры: :date_from, :date_to — границы периода включительно (ISO YYYY-MM-DD).
-- Все суммы в копейках.
--   выручка        = Σ qty × unit_price продаж периода − Σ возвратов периода по цене продажи
--   себестоимость  = Σ списаний FIFO продаж периода − Σ себестоимости возвратов периода
--   расходы        = Σ expenses.amount с датой в периоде
--   прибыль        = выручка − себестоимость − расходы
-- Возврат относится к периоду по дате возврата, а не по дате исходной продажи.
WITH
sales_in_period AS (
    SELECT id, product_id, marketplace_id, qty, unit_price
    FROM sales
    WHERE sale_date BETWEEN :date_from AND :date_to
),
sales_revenue AS (
    SELECT product_id, marketplace_id,
           SUM(qty)              AS qty_sold,
           SUM(qty * unit_price) AS sales_revenue
    FROM sales_in_period
    GROUP BY product_id, marketplace_id
),
sales_cogs AS (
    SELECT s.product_id, s.marketplace_id,
           SUM(fa.qty * p.unit_cost) AS sales_cogs
    FROM sales_in_period s
    JOIN fifo_allocations fa ON fa.sale_id = s.id
    JOIN purchases p         ON p.id = fa.purchase_id
    GROUP BY s.product_id, s.marketplace_id
),
returns_in_period AS (
    SELECT r.id, s.product_id, s.marketplace_id, r.qty, s.unit_price
    FROM returns r
    JOIN sales s ON s.id = r.sale_id
    WHERE r.return_date BETWEEN :date_from AND :date_to
),
returns_amount AS (
    SELECT product_id, marketplace_id,
           SUM(qty)              AS qty_returned,
           SUM(qty * unit_price) AS returns
    FROM returns_in_period
    GROUP BY product_id, marketplace_id
),
returns_cogs AS (
    SELECT r.product_id, r.marketplace_id,
           SUM(ra.qty * p.unit_cost) AS returns_cogs
    FROM returns_in_period r
    JOIN return_allocations ra ON ra.return_id = r.id
    JOIN purchases p           ON p.id = ra.purchase_id
    GROUP BY r.product_id, r.marketplace_id
),
expenses_in_period AS (
    SELECT product_id, marketplace_id,
           SUM(CASE WHEN expense_type = 'commission' THEN amount ELSE 0 END) AS commission,
           SUM(CASE WHEN expense_type = 'logistics'  THEN amount ELSE 0 END) AS logistics,
           SUM(CASE WHEN expense_type = 'ads'        THEN amount ELSE 0 END) AS ads,
           SUM(amount)                                                      AS expenses
    FROM expenses
    WHERE expense_date BETWEEN :date_from AND :date_to
    GROUP BY product_id, marketplace_id
),
-- Связка попадает в отчёт, если в периоде есть продажи, возвраты или расходы.
pairs AS (
    SELECT product_id, marketplace_id FROM sales_revenue
    UNION
    SELECT product_id, marketplace_id FROM returns_amount
    UNION
    SELECT product_id, marketplace_id FROM expenses_in_period
),
figures AS (
    SELECT
        pairs.product_id,
        pairs.marketplace_id,
        COALESCE(sr.qty_sold, 0)     AS qty_sold,
        COALESCE(ra.qty_returned, 0) AS qty_returned,
        COALESCE(ra.returns, 0)      AS returns,
        COALESCE(sr.sales_revenue, 0) - COALESCE(ra.returns, 0)   AS revenue,
        COALESCE(sc.sales_cogs, 0)    - COALESCE(rc.returns_cogs, 0) AS cogs,
        COALESCE(e.commission, 0) AS commission,
        COALESCE(e.logistics, 0)  AS logistics,
        COALESCE(e.ads, 0)        AS ads,
        COALESCE(e.expenses, 0)   AS expenses
    FROM pairs
    LEFT JOIN sales_revenue sr ON sr.product_id = pairs.product_id AND sr.marketplace_id = pairs.marketplace_id
    LEFT JOIN sales_cogs sc    ON sc.product_id = pairs.product_id AND sc.marketplace_id = pairs.marketplace_id
    LEFT JOIN returns_amount ra ON ra.product_id = pairs.product_id AND ra.marketplace_id = pairs.marketplace_id
    LEFT JOIN returns_cogs rc  ON rc.product_id = pairs.product_id AND rc.marketplace_id = pairs.marketplace_id
    LEFT JOIN expenses_in_period e
                               ON e.product_id = pairs.product_id AND e.marketplace_id = pairs.marketplace_id
)
SELECT
    pr.id   AS product_id,
    pr.sku  AS sku,
    pr.name AS product_name,
    m.id    AS marketplace_id,
    m.code  AS marketplace_code,
    m.name  AS marketplace_name,
    f.qty_sold, f.qty_returned, f.returns, f.revenue, f.cogs,
    f.commission, f.logistics, f.ads, f.expenses,
    f.revenue - f.cogs - f.expenses AS profit
FROM figures f
JOIN products pr    ON pr.id = f.product_id
JOIN marketplaces m ON m.id = f.marketplace_id
ORDER BY pr.name, m.name;
