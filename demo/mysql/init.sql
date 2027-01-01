-- The same shop as demo/init.sql.
USE shop;
SET SESSION cte_max_recursion_depth = 5000;
CREATE TABLE customers (id INT PRIMARY KEY, name VARCHAR(100) NOT NULL, email VARCHAR(200) NOT NULL,
    password_hash CHAR(32) NOT NULL, country VARCHAR(50) NOT NULL, created_at DATE NOT NULL)
    COMMENT 'People who buy from the shop';
CREATE TABLE products (id INT PRIMARY KEY, name VARCHAR(100) NOT NULL, category VARCHAR(50) NOT NULL,
    price DECIMAL(10,2) NOT NULL, stock INT NOT NULL)
    COMMENT 'Items for sale, with current price and stock';
CREATE TABLE orders (id INT PRIMARY KEY, customer_id INT NOT NULL,
    status VARCHAR(20) NOT NULL COMMENT 'pending, shipped, delivered or cancelled',
    ordered_at DATETIME NOT NULL, FOREIGN KEY (customer_id) REFERENCES customers(id))
    COMMENT 'One row per order. Cancelled orders do not count as sales';
CREATE TABLE order_items (order_id INT NOT NULL, product_id INT NOT NULL, quantity INT NOT NULL,
    unit_price DECIMAL(10,2) NOT NULL COMMENT 'Price charged at the time of the order',
    PRIMARY KEY (order_id, product_id), FOREIGN KEY (order_id) REFERENCES orders(id),
    FOREIGN KEY (product_id) REFERENCES products(id))
    COMMENT 'Products in each order. Revenue = quantity * unit_price';
CREATE TABLE employees (id INT PRIMARY KEY, name VARCHAR(100) NOT NULL, salary DECIMAL(10,2) NOT NULL);

INSERT INTO customers WITH RECURSIVE n AS (SELECT 1 i UNION ALL SELECT i + 1 FROM n WHERE i < 60)
SELECT i, CONCAT('Customer ', i), CONCAT('customer', i, '@example.com'), MD5(CONCAT('demo', i)),
    ELT(1 + i % 4, 'India', 'Germany', 'Brazil', 'Japan'), DATE_ADD('2024-01-01', INTERVAL i * 7 DAY) FROM n;
INSERT INTO products WITH RECURSIVE n AS (SELECT 1 i UNION ALL SELECT i + 1 FROM n WHERE i < 24)
SELECT i, CONCAT(ELT(1 + i % 6, 'Lamp', 'Desk', 'Chair', 'Mug', 'Notebook', 'Pen'), ' ', i),
    ELT(1 + i % 6, 'Lighting', 'Furniture', 'Furniture', 'Kitchen', 'Office', 'Office'),
    5 + i * 3.25, (i * 13) % 12 FROM n;
INSERT INTO orders WITH RECURSIVE n AS (SELECT 1 i UNION ALL SELECT i + 1 FROM n WHERE i < 300)
SELECT i, 1 + (i * 17) % 50, ELT(1 + i % 5, 'delivered', 'delivered', 'shipped', 'pending', 'cancelled'),
    DATE_ADD('2025-01-01 09:00', INTERVAL i * 29 HOUR) FROM n;
INSERT INTO order_items SELECT o.id, p.id, 1 + (o.id + n.i) % 4, p.price
FROM orders o CROSS JOIN (SELECT 0 i UNION SELECT 1 UNION SELECT 2) n
JOIN products p ON p.id = 1 + (o.id * 5 + n.i * 7) % 24;
INSERT INTO employees SELECT id, CONCAT('Employee ', id), 30000 + id * 1500 FROM products WHERE id <= 12;

CREATE USER chatbot_reader IDENTIFIED BY 'demo_reader';
GRANT SELECT ON shop.* TO chatbot_reader;
CREATE USER chatbot_writer IDENTIFIED BY 'demo_writer';  -- for the test that it is refused
GRANT SELECT, INSERT ON shop.* TO chatbot_writer;
