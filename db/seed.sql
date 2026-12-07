-- Sample data: 1,000 customers, each with one EGP account holding 10,000.00.
-- Total money in the system = 10,000,000.00 — the tests check this never changes.
USE bank;

INSERT INTO customers (id, full_name, email)
SELECT gen_random_uuid(),
       'Customer ' || i::STRING,
       'customer' || i::STRING || '@example.com'
FROM generate_series(1, 1000) AS g(i)
ON CONFLICT (email) DO NOTHING;

INSERT INTO accounts (customer_id, currency, opening_balance, balance)
SELECT c.id, 'EGP', 10000.00, 10000.00
FROM customers AS c
WHERE NOT EXISTS (SELECT 1 FROM accounts AS a WHERE a.customer_id = c.id);
