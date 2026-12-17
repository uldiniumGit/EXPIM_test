-- SQL-отчёт EXPIM: сводка, выручка/прибыль по продажам с FIFO-детализацией и расходы.
-- run_report.py разделяет запросы по маркерам ниже и выполняет их с параметрами:
-- :start_date и :end_date (YYYY-MM-DD).

-- QUERY: summary
WITH sale_revenue AS (
    SELECT sl.id AS sale_line_id,
           COALESCE((
               SELECT fo.amount_minor
               FROM financial_operation fo
               WHERE fo.sale_id = s.id AND fo.operation_type = 'sale_revenue'
               ORDER BY fo.id DESC LIMIT 1
           ), sl.quantity * sl.unit_price_minor) AS revenue_minor
    FROM sale s
    JOIN sale_line sl ON sl.sale_id = s.id
    WHERE s.occurred_at BETWEEN :start_date AND :end_date
), sales AS (
    SELECT s.id AS sale_id,
           s.marketplace_id,
           sl.product_id,
           SUM(sr.revenue_minor) AS revenue_minor,
           SUM(COALESCE((
               SELECT SUM(fa.quantity * fa.unit_cost_minor)
               FROM fifo_allocation fa
               WHERE fa.sale_line_id = sl.id
           ), 0)) AS cogs_minor
     FROM sale s
     JOIN sale_line sl ON sl.sale_id = s.id
     JOIN sale_revenue sr ON sr.sale_line_id = sl.id
    WHERE s.occurred_at BETWEEN :start_date AND :end_date
    GROUP BY s.id, s.marketplace_id, sl.product_id
), expenses AS (
    SELECT sale_id,
           marketplace_id,
           product_id,
           SUM(amount_minor) AS expenses_minor
    FROM financial_operation
    WHERE occurred_at BETWEEN :start_date AND :end_date
      AND operation_type IN ('commission', 'logistics', 'advertising', 'other_expense')
    GROUP BY sale_id, marketplace_id, product_id
)
SELECT p.name AS product,
       m.name AS marketplace,
       SUM(s.revenue_minor) AS revenue_minor,
       SUM(s.cogs_minor) AS cogs_minor,
       SUM(COALESCE(e.expenses_minor, 0)) AS expenses_minor,
       SUM(s.revenue_minor - s.cogs_minor - COALESCE(e.expenses_minor, 0)) AS profit_minor
FROM sales s
JOIN product p ON p.id = s.product_id
JOIN marketplace m ON m.id = s.marketplace_id
LEFT JOIN expenses e
  ON e.sale_id = s.sale_id
 AND e.marketplace_id = s.marketplace_id
 AND e.product_id = s.product_id
GROUP BY p.id, m.id
ORDER BY profit_minor DESC;

-- QUERY: sales_detail
WITH sale_revenue AS (
    SELECT sl.id AS sale_line_id,
           COALESCE((
               SELECT fo.amount_minor
               FROM financial_operation fo
               WHERE fo.sale_id = s.id
                 AND fo.operation_type = 'sale_revenue'
               ORDER BY fo.id DESC LIMIT 1
           ), sl.quantity * sl.unit_price_minor) AS revenue_minor
    FROM sale s
    JOIN sale_line sl ON sl.sale_id = s.id
    WHERE s.occurred_at BETWEEN :start_date AND :end_date
)
SELECT s.id AS sale_id,
       s.occurred_at AS sale_date,
       m.name AS marketplace,
       p.name AS product,
       sl.quantity,
       sl.unit_price_minor,
       sr.revenue_minor AS sale_revenue_minor,
       r.occurred_at AS receipt_date,
       fa.quantity AS allocated_quantity,
       fa.unit_cost_minor,
       fa.quantity * fa.unit_cost_minor AS allocated_cost_minor,
       sr.revenue_minor - COALESCE((
           SELECT SUM(allocation.quantity * allocation.unit_cost_minor)
           FROM fifo_allocation allocation
           WHERE allocation.sale_line_id = sl.id
       ), 0) - COALESCE((
           SELECT SUM(fo.amount_minor)
           FROM financial_operation fo
           WHERE fo.sale_id = s.id
             AND fo.operation_type IN ('commission', 'logistics', 'advertising', 'other_expense')
       ), 0) AS profit_after_expenses_minor
FROM sale s
JOIN marketplace m ON m.id = s.marketplace_id
JOIN sale_line sl ON sl.sale_id = s.id
JOIN sale_revenue sr ON sr.sale_line_id = sl.id
JOIN product p ON p.id = sl.product_id
LEFT JOIN fifo_allocation fa ON fa.sale_line_id = sl.id
LEFT JOIN receipt_line rl ON rl.id = fa.receipt_line_id
LEFT JOIN receipt r ON r.id = rl.receipt_id
WHERE s.occurred_at BETWEEN :start_date AND :end_date
ORDER BY s.occurred_at, s.id, r.occurred_at, fa.id;

-- QUERY: expenses_detail
SELECT fo.occurred_at,
       m.name AS marketplace,
       p.name AS product,
       fo.operation_type,
       fo.description,
       fo.amount_minor
FROM financial_operation fo
LEFT JOIN marketplace m ON m.id = fo.marketplace_id
LEFT JOIN product p ON p.id = fo.product_id
WHERE fo.occurred_at BETWEEN :start_date AND :end_date
       AND fo.operation_type IN ('commission', 'logistics', 'advertising', 'other_expense')
ORDER BY fo.occurred_at, m.name, p.name, fo.id;
