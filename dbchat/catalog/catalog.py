"""Table descriptions of one database, kept in memory, and the table search."""

import logging
import re
import threading
from dataclasses import replace

from dbchat.config import ConfigError, DatabaseConfig
from dbchat.connectors.base import Connector, Table

log = logging.getLogger(__name__)


class Catalog:
    def __init__(self, name: str, config: DatabaseConfig, connector: Connector):
        self.name = name
        self.config = config
        self.connector = connector
        self._tables: list[Table] | None = None
        self._lock = threading.Lock()

    def tables(self) -> list[Table]:
        """All tables, unfiltered. Read from the database on first use."""
        with self._lock:
            if self._tables is None:
                self._tables = self._load()
            return self._tables

    def sync(self) -> list[Table]:
        """Read the tables again, after the database has changed."""
        with self._lock:
            self._tables = self._load()
            return self._tables

    def _load(self) -> list[Table]:
        tables = self.connector.introspect()
        known = {(table.key, column.name) for table in tables for column in table.columns}
        config = self.config
        masked = config.column_keys(config.masked_columns, "masked_columns")
        missing = (config.hidden_keys() | masked) - known
        if missing:
            # Probably a typo or a renamed column, so the real one would be visible.
            names = sorted(".".join(key) for key in missing)
            raise ConfigError(f"{self.name}: hidden or masked columns do not exist: {names}")

        texts = {self.config.table_key(k): v for k, v in self.config.table_descriptions.items()}
        for key in texts.keys() - {table.key for table in tables}:
            log.warning("%s: table_descriptions names an unknown table %s", self.name, key)
        return [
            replace(table, description=texts.get(table.key, table.description)) for table in tables
        ]


def _words(text: str) -> set[str]:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)  # orderItems -> order Items
    words = set()
    for word in re.findall(r"[^\W_]+", text.lower()):
        if word.endswith("ies") and len(word) > 4:
            word = word[:-3] + "y"
        elif word.endswith("s") and not word.endswith("ss") and len(word) > 3:
            word = word[:-1]
        words.add(word)
    return words


def search_tables(tables: list[Table], query: str, limit: int = 8) -> list[Table]:
    """Rank tables by shared words: name first, then description, then columns."""
    wanted = _words(query)

    def score(table: Table) -> int:
        columns = _words(" ".join(f"{c.name} {c.description}" for c in table.columns))
        return (
            5 * len(wanted & _words(table.name))
            + 2 * len(wanted & _words(table.description))
            + len(wanted & columns)
        )

    scored = [(score(table), table) for table in tables]
    ranked = sorted((item for item in scored if item[0]), key=lambda item: -item[0])
    return [table for _, table in ranked[:limit]]
