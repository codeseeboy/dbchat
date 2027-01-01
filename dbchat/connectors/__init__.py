from dbchat.config import ConfigError, DatabaseConfig, require_env
from dbchat.connectors.base import Connector
from dbchat.connectors.mongodb import MongoDBConnector
from dbchat.connectors.mysql import MySQLConnector
from dbchat.connectors.postgres import PostgresConnector
from dbchat.connectors.sqlserver import SQLServerConnector

CONNECTORS: dict[str, type[Connector]] = {
    "postgres": PostgresConnector,
    "mysql": MySQLConnector,  # and MariaDB
    "sqlserver": SQLServerConnector,
    "mongodb": MongoDBConnector,
}


def create_connector(config: DatabaseConfig) -> Connector:
    if config.type not in CONNECTORS:
        raise ConfigError(f"unknown database type '{config.type}', use one of {list(CONNECTORS)}")
    return CONNECTORS[config.type](config, require_env(config.dsn_env))
