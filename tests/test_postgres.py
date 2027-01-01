import time

import pytest

from dbchat.connectors.base import ConnectorError
from dbchat.connectors.postgres import PostgresConnector

pytestmark = pytest.mark.integration


def test_introspect(shop):
    tables = {table.key: table for table in shop.introspect()}
    orders = tables["public.orders"]
    assert [c.name for c in orders.columns] == ["id", "customer_id", "status", "ordered_at"]
    assert orders.columns[0].primary_key and not orders.columns[1].primary_key
    assert orders.foreign_keys[0].ref_table == "public.customers"
    assert "Cancelled" in orders.description


# These skip the validator on purpose: the database layer must hold on its own.
@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders",
        "SELECT 1; DELETE FROM orders",
        "WITH d AS (DELETE FROM orders RETURNING id) SELECT * FROM d",
        "SELECT id FROM orders FOR UPDATE",
        "SELECT 1; COMMIT; START TRANSACTION READ WRITE; DELETE FROM order_items",
    ],
)
def test_database_refuses_writes(shop, sql):
    with pytest.raises(ConnectorError):
        shop.execute(sql)
    assert shop.execute("SELECT count(*) FROM orders").rows == [[300]]
    assert shop.execute("SELECT count(*) FROM order_items").rows == [[900]]


def test_timeout(demo_config, shop):
    config = demo_config.databases["shop"].model_copy(update={"timeout_seconds": 0.5})
    connector = PostgresConnector(config, shop.dsn)
    started = time.monotonic()
    with pytest.raises(ConnectorError, match="longer than 0.5 seconds"):
        connector.execute("SELECT pg_sleep(20)")
    assert time.monotonic() - started < 5
    connector.close()


def test_login_that_can_write_is_refused(demo_config, shop):
    dsn = shop.dsn.replace("chatbot_reader:demo_reader", "demo_owner:demo_owner")
    connector = PostgresConnector(demo_config.databases["shop"], dsn)
    with pytest.raises(ConnectorError, match="not read-only"):
        connector.introspect()
    connector.close()
