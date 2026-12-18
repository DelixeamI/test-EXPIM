-- Остатки по партиям на дату :as_of (ISO YYYY-MM-DD, включительно). Используется в app/report.py:
-- сводка остатков по товарам и детализация «из каких партий сложился остаток».
-- Остаток партии = поступило (если партия пришла не позже :as_of)
--                  − списано FIFO продажами с датой не позже :as_of
--                  + возвращено покупателями с датой не позже :as_of (по исходной партии).
-- FIFO обрабатывает операции по дате, поэтому списания до :as_of не зависят
-- от более поздних операций, и готовые таблицы списаний дают точный остаток на любую дату.
-- Товар без партий возвращается одной строкой с purchase_id = NULL, чтобы попасть в сводку с нулём.
-- Суммы в копейках.
WITH lot_left AS (
    SELECT
        p.id,
        p.product_id,
        p.purchase_date,
        p.qty AS qty_in,
        p.unit_cost,
        p.qty
          - COALESCE((
              SELECT SUM(fa.qty)
              FROM fifo_allocations fa
              JOIN sales s ON s.id = fa.sale_id
              WHERE fa.purchase_id = p.id AND s.sale_date <= :as_of
          ), 0)
          + COALESCE((
              SELECT SUM(ra.qty)
              FROM return_allocations ra
              JOIN returns r ON r.id = ra.return_id
              WHERE ra.purchase_id = p.id AND r.return_date <= :as_of
          ), 0) AS qty_left
    FROM purchases p
    WHERE p.purchase_date <= :as_of
)
SELECT
    pr.id            AS product_id,
    pr.sku           AS sku,
    pr.name          AS product_name,
    l.id             AS purchase_id,
    l.purchase_date  AS purchase_date,
    l.qty_in         AS qty_in,
    l.unit_cost      AS unit_cost,
    COALESCE(l.qty_left, 0)               AS qty_left,
    COALESCE(l.qty_left * l.unit_cost, 0) AS value_left
FROM products pr
LEFT JOIN lot_left l ON l.product_id = pr.id
ORDER BY pr.name, l.purchase_date, l.id;
