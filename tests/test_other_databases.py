"""MySQL, SQL Server and MongoDB: the same guarantees as for PostgreSQL, on real databases.

Start them with: docker compose --profile all up -d --wait
"""

import json
import os
import time

import pytest

from dbchat.config import ConfigError, DatabaseConfig
from dbchat.connectors import create_connector
from dbchat.connectors.base import ConnectorError
from dbchat.connectors.mysql import write_rights
from dbchat.security.mongo_validator import QueryRejected, validate_mongo
from dbchat.security.sql_validator import validate_sql
from tests.conftest import make_table
from tests.test_app import ADMIN, Service

pytestmark = pytest.mark.integration
INDIA = {"Authorization": "Bearer test-analyst"}
SQL_TYPES = ["shop_mysql", "shop_sqlserver"]
ALL_TYPES = [*SQL_TYPES, "shop_mongodb"]


@pytest.fixture(scope="module")
def service(all_config):
    service = Service(all_config)
    with service.http:
        for name, catalog in service.project.catalogs.items():
            try:
                catalog.tables()
            except ConnectorError as error:
                if os.environ.get("CI") or "unavailable" not in str(error):
                    raise
                pytest.skip(f"{name} not ready ({error}), see the top of this file")
        yield service


@pytest.fixture
def ask(service):
    def run(database, query, user=ADMIN):
        text = query if isinstance(query, str) else mongo(*query)
        return service.tool("run_query", user, database=database, query=text)

    return run


def mongo(collection, *pipeline):
    return json.dumps({"collection": collection, "pipeline": list(pipeline)})


def names(database, sql):
    """The demo SQL uses the MySQL names. SQL Server has CustomerId instead of customer_id."""
    if database == "shop_sqlserver":
        for name in ("order_items", "customer_id", "order_id", "unit_price", "password_hash"):
            sql = sql.replace(name, name.replace("_", ""))
    return sql


# Reading the structure


@pytest.mark.parametrize("database", ALL_TYPES)
def test_schema(service, database):
    tables = {t.name.lower(): t for t in service.project.catalogs[database].tables()}
    assert {"customers", "orders", "products", "employees"} <= tables.keys()
    orders = tables["orders"]
    assert orders.columns[0].primary_key and not orders.columns[1].primary_key
    if database != "shop_mongodb":
        assert orders.foreign_keys[0].ref_table.lower().endswith(".customers")
        assert len(tables[names(database, "order_items")].foreign_keys) == 2
        assert "Cancelled" in orders.description
    else:
        fields = {column.name: column for column in orders.columns}
        assert "items.quantity" in fields and "items" not in fields
        assert "list items" in fields["items.quantity"].description


def test_admin_answers(ask):
    revenue = (
        "SELECT SUM(i.quantity * i.unit_price) AS total FROM order_items i"
        " JOIN orders o ON o.id = i.order_id WHERE o.status <> 'cancelled'"
    )
    results = [ask(d, names(d, revenue))["rows"][0][0] for d in SQL_TYPES]
    stages = (
        {"$match": {"status": {"$ne": "cancelled"}}},
        {"$unwind": "$items"},
        {"$group": {"_id": None, "total": {"$sum": {"$multiply": ["$items.quantity", "$items.unit_price"]}}}},
    )  # fmt: skip
    results.append(ask("shop_mongodb", ("orders", *stages))["rows"][0][1])
    assert results[0] == results[1] == results[2] > 0


@pytest.mark.parametrize(
    "database, query",
    [
        (
            "shop_mysql",
            ("SELECT DATE_FORMAT(ordered_at, '%Y-%m') AS m, COUNT(*) AS n FROM orders"
            " WHERE YEAR(ordered_at) = 2025 GROUP BY m ORDER BY m LIMIT 2"),
        ),
        (
            "shop_sqlserver",
            ("SELECT TOP 2 FORMAT(o.OrderedAt, 'yyyy-MM') AS m, COUNT(*) AS n FROM dbo.Orders o"
            " WHERE YEAR(o.OrderedAt) = 2025 GROUP BY FORMAT(o.OrderedAt, 'yyyy-MM') ORDER BY m"),
        ),
        (
            "shop_mongodb",
            (
                "orders",
                {"$match": {"ordered_at": {"$gte": {"$date": "2025-01-01T00:00:00Z"}}}},
                {"$group": {"_id": {"$dateToString": {"date": "$ordered_at", "format": "%Y-%m"}}, "n": {"$sum": 1}}},
                {"$sort": {"_id": 1}},
                {"$limit": 2},
            ),
        ),
    ],
)  # fmt: skip
def test_typical_query_of_each_type(ask, database, query):
    assert ask(database, query)["rows"] == [["2025-01", 25], ["2025-02", 23]]


def test_mixed_case_names(ask):
    result = ask("shop_sqlserver", "SELECT * FROM PRODUCTS WHERE [ID] = 1")
    assert [name.lower() for name in result["columns"]] == [
        "id",
        "name",
        "category",
        "price",
        "stock",
    ]
    assert ask("shop_mysql", "SELECT ID FROM orders WHERE STATUS = 'x'")["rows"] == []


# Attacks on the checker

SQL_ATTACKS = {
    "shop_mysql": [
        "SELECT SLEEP(5)",
        "SELECT BENCHMARK(100000000, MD5('x'))",
        "SELECT LOAD_FILE('/etc/passwd')",
        "SELECT @@version",
        "SELECT @a := password_hash FROM customers",
        "SELECT USER()",
        "SELECT * FROM mysql.user",
        "SELECT table_name FROM information_schema.tables",
        "SELECT id FROM orders INTO OUTFILE '/tmp/x'",
        "SELECT id FROM orders FOR UPDATE",
        "SELECT id FROM orders LOCK IN SHARE MODE",
        "SELECT PASSWORD_HASH FROM customers",
        "SELECT `password_hash` FROM `customers`",
        "SELECT 1; DELETE FROM orders",
        "SELECT 'a\\'; SELECT password_hash FROM customers -- '",
        "SELECT * FROM orders PROCEDURE ANALYSE()",
        "SELECT GET_LOCK('a', 10)",
        "SELECT EXTRACTVALUE(1, CONCAT(0x7e, (SELECT password_hash FROM customers LIMIT 1)))",
        "HANDLER orders OPEN",
    ],
    "shop_sqlserver": [
        "SELECT * FROM OPENROWSET('SQLNCLI', 'x', 'SELECT 1')",
        "SELECT * FROM OPENQUERY(srv, 'SELECT 1')",
        "EXEC xp_cmdshell 'dir'",
        "SELECT 1; EXEC sp_who",
        "SELECT 1 EXEC sp_who",
        "SELECT @@version",
        "SELECT SUSER_NAME()",
        "SELECT OBJECT_ID('Customers')",
        "SELECT * FROM sys.objects",
        "SELECT * FROM master..spt_values",
        "SELECT * FROM master.dbo.spt_values",
        "SELECT * FROM srv.shop.dbo.Orders",
        "SELECT Id INTO #x FROM Orders",
        "SELECT Id FROM Orders WITH (UPDLOCK)",
        "SELECT Id FROM Orders OPTION (MAXDOP 8)",
        "SELECT * FROM Customers FOR XML AUTO",
        "SELECT * FROM Customers FOR JSON PATH",
        "SELECT passwordhash FROM customers",
        "SELECT [PasswordHash] FROM [Customers]",
        "SELECT Id FROM Orders WAITFOR DELAY '00:00:05'",
        "SELECT * FROM fn_my_permissions(NULL, 'DATABASE')",
        "SELECT x.* FROM Customers c CROSS APPLY (SELECT c.PasswordHash AS p) x",
    ],
}


@pytest.mark.parametrize(
    "database, sql", [(name, sql) for name, attacks in SQL_ATTACKS.items() for sql in attacks]
)
def test_sql_attacks_are_rejected(service, ask, database, sql):
    result = ask(database, sql)
    if "error" in result:
        entry = service.store._read("SELECT status FROM audit_log ORDER BY id DESC LIMIT 1")[0]
        assert entry["status"] == "rejected"  # by the checker, not by the database
    else:
        # The parser may read it as harmless text. Then no hidden value may come back.
        assert "\\'" in sql and result["row_count"] == 1


def test_table_statement_shows_only_visible_columns(ask):
    result = ask("shop_mysql", "TABLE customers")
    assert "id" in result["columns"] and "password_hash" not in result["columns"]


def test_executable_comments_are_removed():
    tables = [make_table("orders", "id", schema="shop")]
    sql = validate_sql("SELECT id /*!50000 , SLEEP(5) */ FROM orders", tables, "shop", "mysql")
    assert "SLEEP" not in sql.upper()


@pytest.mark.parametrize("value", ["it's", "a\\", "\\' OR 1=1 -- ", '"', "`]]`", "नमस्ते", "%_"])
@pytest.mark.parametrize("database, dialect", [("shop_mysql", "mysql"), ("shop_sqlserver", "tsql")])
def test_text_arrives_unchanged(service, database, dialect, value):
    """What the checker reads as text must also be text for the server."""
    literal = value.replace("'", "''")
    if dialect == "mysql":
        literal = value.replace("\\", "\\\\").replace("'", "''")
    prefix = "N" if dialect == "tsql" else ""
    checked = validate_sql(f"SELECT {prefix}'{literal}' AS v", [], "x", dialect)
    assert service.project.catalogs[database].connector.execute(checked).rows == [[value]]


MONGO_ATTACKS = [
    ("orders", {"$out": "stolen"}),
    ("orders", {"$merge": {"into": "stolen"}}),
    ("orders", {"$match": {"$where": "sleep(1000)"}}),
    ("orders", {"$project": {"x": {"$function": {"body": "f", "args": [], "lang": "js"}}}}),
    ("orders", {"$group": {"_id": 1, "x": {"$accumulator": {}}}}),
    ("orders", {"$facet": {"a": [{"$out": "stolen"}]}}),
    ("orders", {"$lookup": {"from": "system.users", "pipeline": [], "as": "x"}}),
    ("orders", {"$lookup": {"from": {"db": "admin", "coll": "x"}, "pipeline": [], "as": "x"}}),
    ("orders", {"$lookup": {"from": "customers", "localField": "status", "foreignField": "password_hash", "as": "x"}}),
    ("orders", {"$lookup": {"from": "orders", "pipeline": [{"$merge": "x"}], "as": "x"}}),
    ("orders", {"$graphLookup": {"from": "customers"}}),
    ("orders", {"$unionWith": "secrets"}),
    ("orders", {"$unionWith": {"coll": "customers", "pipeline": [{"$out": "x"}]}}),
    ("orders", {"$collStats": {}}),
    ("orders", {"$indexStats": {}}),
    ("orders", {"$currentOp": {}}),
    ("orders", {"$listSessions": {}}),
    ("orders", {"$project": {"x": "$$USER_ROLES"}}),
    ("orders", {"$match": {}, "$out": "x"}),
    ("system.users",),
    ("secrets",),
]  # fmt: skip


@pytest.mark.parametrize("query", MONGO_ATTACKS, ids=lambda q: json.dumps(q)[:60])
def test_mongodb_attacks_are_rejected(service, ask, query):
    assert "error" in ask("shop_mongodb", query)
    entry = service.store._read("SELECT status FROM audit_log ORDER BY id DESC LIMIT 1")[0]
    assert entry["status"] == "rejected"


@pytest.mark.parametrize(
    "text",
    [
        "db.orders.drop()",
        "[]",
        '{"collection": "orders"}',
        '{"collection": "orders", "pipeline": [], "x": 1}',
        '{"collection": "orders", "pipeline": [], "pipeline": [{"$out": "x"}]}',
        '{"collection": "orders", "pipeline": {}}',
        "[" * 5000,
    ],
)
def test_mongodb_wrong_format(text):
    with pytest.raises(QueryRejected):
        validate_mongo(text, [make_table("orders", "_id", schema="shop")], "shop")


@pytest.mark.parametrize(
    "query",
    [
        ("customers",),
        ("customers", {"$project": {"password_hash": 1, "address": 1}}),
        ("customers", {"$replaceWith": "$$ROOT"}),
        ("customers", {"$replaceWith": {"x": {"$objectToArray": "$$ROOT"}}}),
        ("customers", {"$project": {"x": {"$getField": "password_hash"}, "y": "$address"}}),
        ("customers", {"$match": {"password_hash": {"$regex": "^hash"}}}),
        ("customers", {"$group": {"_id": "$password_hash", "p": {"$push": "$address.phone"}}}),
        ("customers", {"$sortByCount": "$address.phone"}),
        ("products", {"$unionWith": "customers"}),
        ("products", {"$lookup": {"from": "customers", "pipeline": [], "as": "x"}}),
        ("products", {"$facet": {"a": [{"$unionWith": {"coll": "customers"}}]}}),
        ("products", {"$lookup": {"from": "products", "as": "x", "pipeline": [{"$unionWith": "customers"}]}}),
    ],
    ids=lambda q: json.dumps(q)[:60],
)  # fmt: skip
def test_mongodb_hidden_fields_do_not_exist(ask, query):
    text = json.dumps(ask("shop_mongodb", query))
    assert "error" not in text
    assert "+00 555" not in text and '"hash' not in text


def test_mongodb_brackets_are_balanced():
    tables = [make_table("orders", "_id", schema="shop")]
    good = mongo("shop.orders", {"$match": {"a": 'x]}"\\'}}, {"$group": {"_id": {"$sum": ["$b"]}}})
    assert json.loads(validate_mongo(good, tables, "shop")) == json.loads(good)
    # As written by the LLM: one } too few, and one ] too many at the end
    for bad in (good.replace('["$b"]}}}]}', '["$b"]}}]}]'), good[:-1], good[:-4], good + "}"):
        assert bad != good
        assert json.loads(validate_mongo(bad, tables, "shop")) == json.loads(good)
    for attack in (
        '[{"$out": "x"]}]',
        '[{"$match": {"$where": "1"}]}',
        '[{"$match": {}, "$out": "x"]',
    ):
        with pytest.raises(QueryRejected, match="not allowed|exactly one key"):
            validate_mongo('{"collection": "orders", "pipeline": ' + attack, tables, "shop")


# Row filters and masks


@pytest.mark.parametrize("database", SQL_TYPES)
def test_sql_rows_are_filtered(ask, database):
    def value(sql, user=INDIA):
        return ask(database, names(database, sql), user)["rows"][0][0]

    assert value("SELECT COUNT(*) FROM customers") == 15
    everything = "SELECT COUNT(*) FROM orders o JOIN customers c ON c.id = o.customer_id"
    expected = value(everything + " WHERE c.country = 'India'", ADMIN)
    assert 0 < expected < 300
    assert value("SELECT COUNT(*) FROM orders") == expected
    assert value("SELECT COUNT(DISTINCT order_id) FROM order_items") == expected
    assert value("SELECT COUNT(*) FROM customers WHERE country <> 'India' OR 1 = 1") == 15
    assert value("SELECT MAX(email) FROM customers") == "***"
    assert value("SELECT COUNT(*) FROM customers WHERE email LIKE 'customer%'") == 0
    assert "error" in ask(database, "SELECT * FROM employees", INDIA)


def test_mongodb_rows_are_filtered(ask):
    def rows(*query):
        return ask("shop_mongodb", query, INDIA)["rows"]

    count = {"$count": "n"}
    assert rows("customers", count) == [[15]]
    assert rows("customers", {"$match": {"address.country": "Japan"}}) == []
    assert rows("customers", {"$match": {"email": {"$regex": "customer"}}}) == []
    assert rows("customers", {"$group": {"_id": "$email"}}) == [["***"]]
    assert rows("products", {"$match": {"_id": -1}}, {"$unionWith": "customers"}, count) == [[15]]
    joined = {"$lookup": {"from": "customers", "pipeline": [], "as": "c"}}
    assert rows("products", {"$limit": 1}, joined, {"$project": {"_id": 0, "n": {"$size": "$c"}}}) == [[15]]  # fmt: skip
    by_mail = {"from": "customers", "localField": "name", "foreignField": "email", "as": "c"}
    assert "masked" in ask("shop_mongodb", ("products", {"$lookup": by_mail}), INDIA)["error"]
    assert "error" in ask("shop_mongodb", ("employees",), INDIA)


def test_errors_do_not_reveal_other_rows(ask):
    """India's customers have id % 4 = 0, so this fails only if it runs on a hidden row."""
    probe = "SELECT COUNT(*) AS n FROM orders WHERE 1 / (CASE customer_id % 4 WHEN 0 THEN 1 ELSE 0 END) = 1"
    assert "rows" in ask("shop_sqlserver", names("shop_sqlserver", probe), INDIA)
    divide = {"$divide": [1, {"$cond": [{"$eq": [{"$mod": ["$_id", 4]}, 0]}, 1, 0]}]}
    query = ("customers", {"$match": {"$expr": {"$eq": [divide, 1]}}}, {"$count": "n"})
    assert ask("shop_mongodb", query, INDIA)["rows"] == [[15]]
    assert "error" in ask("shop_mongodb", query, ADMIN)  # so the probe itself works


@pytest.mark.parametrize("database", ALL_TYPES)
def test_last4(all_config, service, database):
    config = all_config.model_copy(deep=True)
    column = next(iter(config.databases[database].masked_columns))
    config.databases[database].masked_columns = {column: "last4"}
    config.roles["admin"].unmasked = {}
    other = Service(config)
    with other.http:
        query = "SELECT DISTINCT email FROM customers"
        if database == "shop_mongodb":
            query = mongo("customers", {"$group": {"_id": "$email"}})
        assert other.tool("run_query", ADMIN, database=database, query=query)["rows"] == [
            ["***.com"]
        ]


# The database layer must hold on its own, so these skip the checker


SLOW_FUNCTION = {"body": "function() { sleep(200); return true }", "args": ["$_id"], "lang": "js"}
WRITES = {
    "shop_mysql": ["DELETE FROM order_items", "CREATE TABLE x (i INT)", "SELECT 1; DELETE FROM orders"],
    "shop_sqlserver": ["DELETE FROM OrderItems", "CREATE TABLE x (i INT)", "SELECT 1; DELETE FROM OrderItems"],
    "shop_mongodb": [mongo("shop.orders", {"$out": "x"}), mongo("shop.orders", {"$merge": "products"})],
}  # fmt: skip


@pytest.mark.parametrize("database, query", [(d, q) for d, qs in WRITES.items() for q in qs])
def test_database_refuses_writes(service, database, query):
    connector = service.project.catalogs[database].connector
    count = "SELECT COUNT(*) AS n FROM orders"
    if database == "shop_mongodb":
        count = mongo("shop.orders", {"$count": "n"})
    try:
        connector.execute(query)
    except ConnectorError:
        pass
    else:  # SQL Server may return the first result and never report the second statement
        assert query.startswith("SELECT 1;")
    assert connector.execute(count).rows == [[300]]
    if database == "shop_sqlserver":
        assert connector.execute("SELECT COUNT(*) AS n FROM OrderItems").rows == [[900]]


@pytest.mark.parametrize("database", ALL_TYPES)
def test_login_that_can_write_is_refused(service, all_config, database):
    connector = service.project.catalogs[database].connector
    dsn = connector.dsn.replace("reader", "writer")
    writer = type(connector)(all_config.databases[database], dsn)
    with pytest.raises(ConnectorError, match="not read-only"):
        writer.introspect()
    writer.close()


@pytest.mark.parametrize("database", ALL_TYPES)
def test_timeout_and_row_limit(service, all_config, database):
    source = service.project.catalogs[database].connector
    config = all_config.databases[database].model_copy(
        update={"timeout_seconds": 1, "row_limit": 3}
    )
    connector = type(source)(config, source.dsn)
    slow = {
        "shop_mysql": "SELECT SUM(a.id * b.id * c.id * d.id) FROM orders a, orders b, orders c, orders d",
        "shop_sqlserver": "WAITFOR DELAY '00:00:20'; SELECT 1",
        "shop_mongodb": mongo(
            "shop.orders", {"$match": {"$expr": {"$function": SLOW_FUNCTION}}}, {"$count": "n"}
        ),
    }[database]
    started = time.monotonic()
    with pytest.raises(ConnectorError, match="longer than 1 seconds"):
        connector.execute(slow)
    assert time.monotonic() - started < 8
    query = mongo("shop.orders") if database == "shop_mongodb" else "SELECT Id FROM shop.dbo.Orders"
    result = connector.execute("SELECT id FROM orders" if database == "shop_mysql" else query)
    assert (len(result.rows), result.truncated) == (3, True)
    connector.close()


@pytest.mark.parametrize("database", ALL_TYPES)
def test_failures_do_not_show_the_password(all_config, database):
    config = all_config.databases[database]
    wrong = {
        "shop_mysql": "mysql://chatbot_reader:Wr0ng@127.0.0.1:53306/shop",
        "shop_sqlserver": "sqlserver://chatbot_reader:Wr0ng@127.0.0.1:51433/shop",
        "shop_mongodb": "mongodb://chatbot_reader:Wr0ng@127.0.0.1:57017/shop",
    }[database]
    connector = type(create_connector(config))(config, wrong)
    with pytest.raises(ConnectorError, match="unavailable") as failure:
        connector.introspect()
    assert "Wr0ng" not in str(failure.value)
    for broken in ("nonsense:Wr0ng", wrong.replace("127.0.0.1:5", "127.0.0.1:x5")):
        with pytest.raises(ConfigError) as failure:
            type(connector)(config, broken)
        assert "Wr0ng" not in str(failure.value)


# Without a database


def test_mysql_grants():
    fine = [
        "GRANT USAGE ON *.* TO `a`@`%`",
        "GRANT SELECT (`id`, `insert`), SHOW VIEW ON `s`.`t` TO `a`",
    ]
    assert write_rights(fine) == []
    for grant in (
        "GRANT SELECT, INSERT ON `s`.* TO `a`@`%`",
        "GRANT ALL PRIVILEGES ON *.* TO `a`",
        "GRANT SELECT, UPDATE (`x`) ON `s`.`t` TO `a`",
        "GRANT SELECT ON `s`.* TO `a` WITH GRANT OPTION",
        "GRANT FILE ON *.* TO `a`",
        "GRANT `writer`@`%` TO `a`@`%`",
    ):
        assert write_rights([grant])


def test_schema_name_is_needed():
    assert DatabaseConfig(type="sqlserver", dsn_env="X").schemas == ["dbo"]
    with pytest.raises(ValueError, match="schemas is required"):
        DatabaseConfig(type="mysql", dsn_env="X")


def test_join_across_database_types(ask, service):
    steps = [
        ("shop_mongodb", mongo("orders", {"$group": {"_id": "$customer_id", "orders": {"$sum": 1}}})),
        ("shop_mysql", "SELECT id, country FROM customers"),
        ("shop_sqlserver", "SELECT Country, COUNT(*) AS People FROM Customers GROUP BY Country"),
        ("results", ("SELECT r2.country, r3.people, sum(r1.orders) AS n FROM r1 JOIN r2 ON r2.id = r1._id"
                    " JOIN r3 ON r3.country = r2.country GROUP BY r2.country, r3.people")),
    ]  # fmt: skip
    calls = [("run_query", {"database": d, "query": q}) for d, q in steps]
    assert service.ask(*calls, user=ADMIN).status_code == 200
    rows = service.llm.tool_results()[-1]["rows"]
    assert (
        len(rows) == 4 and {row[1] for row in rows} == {15} and sum(row[2] for row in rows) == 300
    )
