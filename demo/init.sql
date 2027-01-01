-- Deterministic demo data: the same rows on every start.
CREATE TABLE customers (
    id int PRIMARY KEY,
    name text NOT NULL,
    email text NOT NULL,
    password_hash text NOT NULL,
    country text NOT NULL,
    created_at date NOT NULL
);
CREATE TABLE products (
    id int PRIMARY KEY,
    name text NOT NULL,
    category text NOT NULL,
    price numeric(10,2) NOT NULL,
    stock int NOT NULL
);
CREATE TABLE orders (
    id int PRIMARY KEY,
    customer_id int NOT NULL REFERENCES customers(id),
    status text NOT NULL,
    ordered_at timestamp NOT NULL
);
CREATE TABLE order_items (
    order_id int NOT NULL REFERENCES orders(id),
    product_id int NOT NULL REFERENCES products(id),
    quantity int NOT NULL,
    unit_price numeric(10,2) NOT NULL,
    PRIMARY KEY (order_id, product_id)
);
CREATE TABLE employees (
    id int PRIMARY KEY,
    name text NOT NULL,
    department text NOT NULL,
    salary numeric(10,2) NOT NULL
);

COMMENT ON TABLE customers IS 'People who buy from the shop';
COMMENT ON TABLE orders IS 'One row per order. Cancelled orders do not count as sales';
COMMENT ON COLUMN orders.status IS 'pending, shipped, delivered or cancelled';
COMMENT ON TABLE order_items IS 'Products in each order. Revenue = quantity * unit_price';
COMMENT ON COLUMN order_items.unit_price IS 'Price charged at the time of the order';
COMMENT ON TABLE products IS 'Items for sale, with current price and stock';
COMMENT ON TABLE employees IS 'Staff and salaries';

INSERT INTO customers
SELECT i, 'Customer ' || i, 'customer' || i || '@example.com', md5('demo' || i),
       (ARRAY['India','Germany','Brazil','Japan'])[1 + i % 4],
       date '2024-01-01' + (i * 7)
FROM generate_series(1, 60) i;

INSERT INTO products
SELECT i, (ARRAY['Lamp','Desk','Chair','Mug','Notebook','Pen'])[1 + i % 6] || ' ' || i,
       (ARRAY['Lighting','Furniture','Furniture','Kitchen','Office','Office'])[1 + i % 6],
       (5 + i * 3.25)::numeric(10,2), (i * 13) % 12
FROM generate_series(1, 24) i;

INSERT INTO orders
SELECT i, 1 + (i * 17) % 50,
       (ARRAY['delivered','delivered','shipped','pending','cancelled'])[1 + i % 5],
       timestamp '2025-01-01 09:00' + (i * interval '29 hours')
FROM generate_series(1, 300) i;

INSERT INTO order_items
SELECT o, p.id, 1 + (o + n) % 4, p.price
FROM generate_series(1, 300) o
CROSS JOIN generate_series(0, 2) n
JOIN products p ON p.id = 1 + (o * 5 + n * 7) % 24;

INSERT INTO employees
SELECT i, 'Employee ' || i, (ARRAY['Sales','Support','Warehouse'])[1 + i % 3], 30000 + i * 1500
FROM generate_series(1, 12) i;

ANALYZE;

-- The only login the service gets.
CREATE ROLE chatbot_reader LOGIN PASSWORD 'demo_reader'
    NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 20;
ALTER ROLE chatbot_reader SET default_transaction_read_only = on;
REVOKE TEMPORARY ON DATABASE shop FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO chatbot_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO chatbot_reader;
