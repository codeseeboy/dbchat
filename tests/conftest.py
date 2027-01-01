import os
from pathlib import Path

import pytest

from dbchat.api.auth import hash_password
from dbchat.config import load_project
from dbchat.connectors import create_connector
from dbchat.connectors.base import Column, ConnectorError, Table

ROOT = Path(__file__).parent.parent
DEMO_ENV = {
    "SHOP_DATABASE_URL": "postgresql://chatbot_reader:demo_reader@127.0.0.1:55432/shop",
    "MYSQL_SHOP_URL": "mysql://chatbot_reader:demo_reader@127.0.0.1:53306/shop",
    "SQLSERVER_SHOP_URL": "sqlserver://chatbot_reader:Demo_reader_1@127.0.0.1:51433/shop",
    "MONGODB_SHOP_URL": "mongodb://chatbot_reader:demo_reader@127.0.0.1:57017/shop",
    "HELPDESK_DATABASE_URL": "postgresql://chatbot_reader:demo_reader@127.0.0.1:55432/helpdesk",
    "HELPDESK_AGENT_KEY": "test-helpdesk-agent",
    "HELPDESK_LEAD_PASSWORD_HASH": hash_password("test-helpdesk-password"),
    "DEMO_ADMIN_KEY": "test-admin",
    "DEMO_ANALYST_KEY": "test-analyst",
    "DEMO_SUPPORT_KEY": "test-support",
    "DEMO_INDIA_PASSWORD_HASH": hash_password("test-india-password"),
    "GROQ_API_KEY": "test-llm-key",
}
os.environ.update(DEMO_ENV)  # tests never use the keys in .env


def make_table(name: str, *columns: str, schema: str = "public") -> Table:
    return Table(schema, name, tuple(Column(column, "text") for column in columns))


@pytest.fixture(scope="session")
def demo_config():
    return load_project(ROOT / "config" / "demo.yaml")


@pytest.fixture(scope="session")
def shop(demo_config):
    connector = create_connector(demo_config.databases["shop"])
    try:
        connector.introspect()
    except ConnectorError as error:
        connector.close()
        if os.environ.get("CI"):
            raise
        pytest.skip(f"demo database not ready ({error}), run: docker compose up -d --wait")
    yield connector
    connector.close()


@pytest.fixture(scope="session")
def all_config():
    return load_project(ROOT / "demo" / "config" / "all.yaml")
