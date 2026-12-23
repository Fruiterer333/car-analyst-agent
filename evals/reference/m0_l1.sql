-- L1-01
-- M0 固定基准 T=2015-07-21；last_quarter=[2015-04-01,2015-06-30]。
SELECT AVG(selling_price) AS avg_deal_price FROM sales_enriched
WHERE sale_date BETWEEN DATE '2015-04-01' AND DATE '2015-06-30'
  AND transmission = 'automatic' AND body_type = 'SUV';

-- L1-02
SELECT COUNT(*) AS deal_count FROM sales_enriched
WHERE sale_date BETWEEN DATE '2015-02-01' AND DATE '2015-02-28';

-- L1-03
SELECT make, COUNT(*) AS deal_count FROM sales_enriched
WHERE make IS NOT NULL GROUP BY make ORDER BY deal_count DESC, make LIMIT 5;

-- L1-04
SELECT AVG(odometer) AS avg_odometer FROM sales_enriched WHERE state = 'fl';

-- L1-05
SELECT MEDIAN(selling_price) AS median_deal_price FROM sales_enriched
WHERE make = 'Toyota' AND LOWER(model) = 'camry';

-- L1-06
SELECT AVG(CASE WHEN premium_ratio IS NULL THEN NULL WHEN premium_ratio > 1 THEN 1.0 ELSE 0.0 END) AS premium_share
FROM sales_enriched;

-- L1-07
-- 已确认：分母只包含 condition 非空记录；全空时返回 NULL。
SELECT COUNT(*) FILTER (WHERE condition < 20) * 1.0 / NULLIF(COUNT(condition), 0) AS low_condition_share
FROM sales_enriched;

-- L1-08
SELECT se.seller_name, COUNT(*) AS deal_count
FROM sales s JOIN sellers se ON s.seller_id = se.seller_id
GROUP BY se.seller_id, se.seller_name ORDER BY deal_count DESC, se.seller_id LIMIT 1;
