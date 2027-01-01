-- The same shop as demo/init.sql, with names in mixed case, as is usual in SQL Server.
IF DB_ID('shop') IS NOT NULL SET NOEXEC ON;
GO
CREATE DATABASE shop;
GO
USE shop;
GO
CREATE TABLE Customers (Id INT PRIMARY KEY, Name NVARCHAR(100) NOT NULL, Email NVARCHAR(200) NOT NULL,
    PasswordHash CHAR(64) NOT NULL, Country NVARCHAR(50) NOT NULL, CreatedAt DATE NOT NULL);
CREATE TABLE Products (Id INT PRIMARY KEY, Name NVARCHAR(100) NOT NULL, Category NVARCHAR(50) NOT NULL,
    Price DECIMAL(10,2) NOT NULL, Stock INT NOT NULL);
CREATE TABLE Orders (Id INT PRIMARY KEY, CustomerId INT NOT NULL REFERENCES Customers(Id),
    Status NVARCHAR(20) NOT NULL, OrderedAt DATETIME2(0) NOT NULL);
CREATE TABLE OrderItems (OrderId INT NOT NULL REFERENCES Orders(Id), ProductId INT NOT NULL REFERENCES Products(Id),
    Quantity INT NOT NULL, UnitPrice DECIMAL(10,2) NOT NULL, PRIMARY KEY (OrderId, ProductId));
CREATE TABLE Employees (Id INT PRIMARY KEY, Name NVARCHAR(100) NOT NULL, Salary DECIMAL(10,2) NOT NULL);
EXEC sp_addextendedproperty 'MS_Description', 'One row per order. Cancelled orders do not count as sales',
    'SCHEMA', 'dbo', 'TABLE', 'Orders';
EXEC sp_addextendedproperty 'MS_Description', 'Products in each order. Revenue = Quantity * UnitPrice',
    'SCHEMA', 'dbo', 'TABLE', 'OrderItems';
EXEC sp_addextendedproperty 'MS_Description', 'pending, shipped, delivered or cancelled',
    'SCHEMA', 'dbo', 'TABLE', 'Orders', 'COLUMN', 'Status';
GO
SELECT TOP 300 ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) AS i INTO #n FROM sys.all_columns;
INSERT INTO Customers SELECT i, CONCAT('Customer ', i), CONCAT('customer', i, '@example.com'),
    CONVERT(CHAR(64), HASHBYTES('SHA2_256', CONCAT('demo', i)), 2),
    CHOOSE(1 + i % 4, 'India', 'Germany', 'Brazil', 'Japan'), DATEADD(DAY, i * 7, '2024-01-01') FROM #n WHERE i <= 60;
INSERT INTO Products SELECT i, CONCAT(CHOOSE(1 + i % 6, 'Lamp', 'Desk', 'Chair', 'Mug', 'Notebook', 'Pen'), ' ', i),
    CHOOSE(1 + i % 6, 'Lighting', 'Furniture', 'Furniture', 'Kitchen', 'Office', 'Office'),
    5 + i * 3.25, (i * 13) % 12 FROM #n WHERE i <= 24;
INSERT INTO Orders SELECT i, 1 + (i * 17) % 50,
    CHOOSE(1 + i % 5, 'delivered', 'delivered', 'shipped', 'pending', 'cancelled'),
    DATEADD(HOUR, i * 29, '2025-01-01 09:00') FROM #n;
INSERT INTO OrderItems SELECT o.Id, p.Id, 1 + (o.Id + n.i) % 4, p.Price
FROM Orders o CROSS JOIN (VALUES (0), (1), (2)) n(i) JOIN Products p ON p.Id = 1 + (o.Id * 5 + n.i * 7) % 24;
INSERT INTO Employees SELECT i, CONCAT('Employee ', i), 30000 + i * 1500 FROM #n WHERE i <= 12;
GO
CREATE LOGIN chatbot_reader WITH PASSWORD = 'Demo_reader_1';
CREATE USER chatbot_reader FOR LOGIN chatbot_reader;
GRANT SELECT ON SCHEMA::dbo TO chatbot_reader;
CREATE LOGIN chatbot_writer WITH PASSWORD = 'Demo_writer_1';  -- for the test that it is refused
CREATE USER chatbot_writer FOR LOGIN chatbot_writer;
GRANT SELECT, INSERT ON SCHEMA::dbo TO chatbot_writer;
GO
