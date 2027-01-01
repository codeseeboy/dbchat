"""Row filters, masking and login, against the real demo database."""

import json

import pytest

from dbchat.api import auth
from dbchat.config import ConfigError
from dbchat.security.language import get_language
from dbchat.security.policies import policies_for
from tests.test_app import ADMIN, ANALYST, Service

pytestmark = pytest.mark.integration
BUILD = get_language("postgres").build_filter
PASSWORD = "test-india-password"


@pytest.fixture
def service(shop, demo_config):
    service = Service(demo_config)
    with service.http:
        yield service


def login(service, password=PASSWORD, user="demo-india", project="demo"):
    body = {"project": project, "username": user, "password": password}
    return service.http.post("/v1/login", json=body)


@pytest.fixture
def india(service):
    return {"Authorization": f"Bearer {login(service).json()['token']}"}


def test_only_allowed_rows(service, india):
    def value(sql):
        return service.query(sql, india)["rows"][0][0]

    assert service.query("SELECT DISTINCT country FROM customers", india)["rows"] == [["India"]]
    assert value("SELECT count(*) FROM customers") == 15
    everything = "SELECT count(*) FROM orders o JOIN customers c ON c.id = o.customer_id"
    expected = service.query(everything + " WHERE c.country = 'India'")["rows"][0][0]
    assert 0 < expected < 300
    assert value("SELECT count(*) FROM orders") == expected
    assert value("SELECT count(DISTINCT order_id) FROM order_items") == expected


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name FROM customers WHERE country <> 'India'",
        "SELECT name FROM customers WHERE country = 'India' OR true",
        "SELECT name FROM customers c WHERE NOT (c.country = 'India')",
        "WITH customers AS (SELECT * FROM public.customers) SELECT name FROM customers",
        "WITH x AS (SELECT * FROM customers) SELECT a.name FROM x a CROSS JOIN x b",
        "SELECT name FROM products UNION SELECT name FROM customers",
        "SELECT (SELECT max(name) FROM customers WHERE country = 'Japan')",
        "SELECT c.name FROM products p LEFT JOIN customers c ON c.country <> 'India'",
        "SELECT 1 FROM products WHERE EXISTS (SELECT 1 FROM customers WHERE country = 'Brazil')",
        "SELECT x.name FROM products p, LATERAL (SELECT name FROM customers) x",
    ],
)
def test_other_rows_cannot_be_reached(service, india, sql):
    others = {
        f"Customer {i}" for i in range(1, 61) if i % 4 != 0
    }  # the demo data puts India at i % 4 == 0
    rows = service.query(sql, india).get("rows", [])
    assert not others & {cell for row in rows for cell in row}
    if "EXISTS" in sql:
        assert rows == []


def test_errors_do_not_reveal_other_rows(service, india):
    """Without the fence, the database can run the cast on rows that the filter removes."""
    # India's customers have id % 4 = 0, so this divides by zero only on a hidden order.
    probe = (
        "SELECT count(*) FROM orders WHERE 1 / (CASE customer_id % 4 WHEN 0 THEN 1 ELSE 0 END) = 1"
    )
    assert "rows" in service.query(probe, india)
    error = service.query("SELECT CAST(name AS int) FROM customers", india)["error"]
    assert "Customer" not in error


def test_masked_values_cannot_be_read_or_compared(service, india):
    rows = service.query("SELECT DISTINCT email FROM customers", india)["rows"]
    assert rows == [["***"]]
    for sql in (
        "SELECT name FROM customers WHERE email = 'customer4@example.com'",
        "SELECT name FROM customers WHERE email LIKE 'customer4%'",
        "SELECT name FROM customers WHERE length(email) > 3",
    ):
        assert service.query(sql, india)["rows"] == []
    schema = service.tool("get_schema", india, database="shop", tables=["customers"])
    assert "Masked" in json.dumps(schema)
    mail = "SELECT email FROM customers WHERE id = 4"
    assert service.query(mail, ANALYST)["rows"] == [["customer4@example.com"]]


def test_last4(shop, demo_config):
    config = demo_config.model_copy(deep=True)
    config.databases["shop"].masked_columns = {"customers.email": "last4", "customers.id": "last4"}
    config.roles["analyst"].unmasked = {}
    service = Service(config)
    with service.http:
        rows = service.query("SELECT email, id FROM customers ORDER BY name LIMIT 1")["rows"]
    assert rows == [["***.com", "***"]]  # short values are hidden completely


def test_user_sees_the_query_without_the_filter_and_the_log_has_both(service, india):
    arguments = {"database": "shop", "query": "SELECT count(*) FROM customers"}
    body = service.ask(("run_query", arguments), user=india).json()
    assert "country" not in body["results"][0]["query"]
    entry = service.store.audit_entries(body["conversation_id"])[1]
    assert "country = 'India'" in entry["executed"] and "country" not in entry["shown"]
    assert "country" not in service.store.queries(body["conversation_id"])[0]["query"]


@pytest.mark.parametrize(
    "text, attributes",
    [
        ("country = :country", {}),
        ("country = :country", {"land": "India"}),
        ("country = 'India') OR (true", {"country": "India"}),
        ("true ORDER BY 1", {}),
        ("country =", {}),
        ("true UNION SELECT 1 FROM t", {}),
        ("true; DROP TABLE x", {}),
        ("", {}),
    ],
)
def test_broken_filters_are_errors(demo_config, text, attributes):
    role = demo_config.roles["country_manager"].model_copy(
        update={"row_filters": {"shop": {"customers": text}}}
    )
    with pytest.raises(ConfigError):
        policies_for(role, attributes, "shop", demo_config.databases["shop"], BUILD)


def test_attributes_are_values_not_sql(demo_config):
    role = demo_config.roles["country_manager"]
    config = demo_config.databases["shop"]
    policies = policies_for(role, {"country": "x' OR '1'='1"}, "shop", config, BUILD)
    condition = policies["public.customers"].row_filter
    assert condition.sql("postgres") == "country = 'x'' OR ''1''=''1'"


def test_filter_on_unknown_table_blocks_the_database(shop, demo_config):
    config = demo_config.model_copy(deep=True)
    config.roles["analyst"].row_filters = {"shop": {"custmers": "true"}}
    service = Service(config)
    with service.http:
        assert "setup is wrong" in service.query("SELECT 1")["error"]


def test_login_and_logout(service, india):
    assert service.http.get("/v1/databases", headers=india).status_code == 200
    sync = service.http.post("/v1/admin/databases/shop/sync", headers=india)
    assert sync.status_code == 403
    assert service.http.post("/v1/logout", headers=india).status_code == 204
    assert service.http.get("/v1/databases", headers=india).status_code == 401
    assert service.http.get("/v1/databases", headers=ADMIN).status_code == 200


def test_wrong_logins(service, monkeypatch):
    assert login(service, project="other").status_code == 401
    assert login(service, user="demo-admin").status_code == 401  # has no password
    for _ in range(auth.MAX_FAILURES):
        assert login(service, "wrong").status_code == 401
    assert login(service).status_code == 429
    monkeypatch.setattr(auth, "LOCK_SECONDS", 0)
    assert login(service).status_code == 200


def test_sessions_end(service, india, monkeypatch):
    logins = service.http.app.state.logins
    token = india["Authorization"].removeprefix("Bearer ")
    assert logins.find(token)
    now = auth.time.time()
    monkeypatch.setattr(auth.time, "time", lambda: now + 13 * 3600)
    assert logins.find(token) is None
    monkeypatch.undo()
    caller, _ = logins._users["demo", "demo-india"]
    logins._users["demo", "demo-india"] = caller, auth.hash_password("a new password")
    assert logins.find(token) is None
