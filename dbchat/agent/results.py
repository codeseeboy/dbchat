"""Joins query results from different databases.

The results of one question are kept by name (r1, r2, …). The LLM can query them with SQL, which
runs in an empty in-memory SQLite database that holds only these results. They were already
filtered and masked for the user, so a join cannot reach anything new.
"""

import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp

from dbchat.config import RESULTS_DATABASE, DatabaseConfig
from dbchat.connectors.base import Column, QueryResult, Table
from dbchat.security.sql_validator import QueryRejected, validate_sql

SCHEMA = "main"  # SQLite's name for its only schema
TIMEOUT_SECONDS = 10
MAX_VALUE_BYTES = 1_000_000


class CombineError(Exception):
    """`str(error)` can quote values from the data."""


@dataclass(frozen=True)
class Limits:
    """What applies to a result. A join gets the strictest value of all its sources."""

    rows: int
    llm_rows: int
    send_rows_to_llm: bool

    @classmethod
    def of(cls, config: DatabaseConfig) -> "Limits":
        return cls(config.row_limit, config.llm_row_limit, config.send_rows_to_llm)

    def __and__(self, other: "Limits") -> "Limits":
        return Limits(
            min(self.rows, other.rows),
            min(self.llm_rows, other.llm_rows),
            self.send_rows_to_llm and other.send_rows_to_llm,
        )


@dataclass(frozen=True)
class _Stored:
    table: Table
    result: QueryResult
    limits: Limits


class Results:
    def __init__(self) -> None:
        self._stored: dict[str, _Stored] = {}

    def add(self, result: QueryResult, limits: Limits) -> tuple[str, list[str]]:
        """Keep a result. Returns its name and its column names, which are made unique."""
        name = f"r{len(self._stored) + 1}"
        columns: list[str] = []
        used: set[str] = set()
        for position, column in enumerate(result.columns, 1):
            unique = base = column or f"column_{position}"
            number = 2
            while unique.lower() in used:
                unique, number = f"{base}_{number}", number + 1
            used.add(unique.lower())
            columns.append(unique)
        table = Table(SCHEMA, name, tuple(Column(column, "") for column in columns))
        self._stored[name] = _Stored(table, result, limits)
        return name, columns

    def check(self, sql: str) -> tuple[str, Limits]:
        """Validate SQL over the results. Returns the SQL to run and the limits that apply."""
        if not self._stored:
            raise QueryRejected(
                f"There are no results yet. Database '{RESULTS_DATABASE}' holds only results of "
                "the current question, so query the other databases first."
            )
        checked = validate_sql(sql, [s.table for s in self._stored.values()], SCHEMA, "sqlite")
        used = self._used(checked)
        for stored in used:
            if stored.result.truncated:
                raise QueryRejected(
                    f"{stored.table.name} is incomplete, as it has too many rows. Repeat its query "
                    "with a filter or grouped by the join key, then combine again."
                )
        limits = (used or list(self._stored.values()))[0].limits
        for stored in used:
            limits &= stored.limits
        return checked, limits

    def _used(self, checked: str) -> list[_Stored]:
        tables = sqlglot.parse_one(checked, read="sqlite").find_all(exp.Table)
        names = dict.fromkeys(table.name for table in tables)
        return [self._stored[name] for name in names if name in self._stored]

    def execute(self, checked: str, limit: int) -> QueryResult:
        connection = sqlite3.connect(":memory:")
        try:
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
            for stored in self._used(checked):
                names = [column.name.replace('"', '""') for column in stored.table.columns]
                declared = ", ".join(f'"{name}"' for name in names)
                connection.execute(f'CREATE TABLE "{stored.table.name}" ({declared})')
                marks = ", ".join("?" * len(names))
                connection.executemany(
                    f'INSERT INTO "{stored.table.name}" VALUES ({marks})',
                    ([_to_sqlite(value) for value in row] for row in stored.result.rows),
                )
            connection.execute("PRAGMA query_only = ON")
            end = time.monotonic() + TIMEOUT_SECONDS
            connection.set_progress_handler(lambda: time.monotonic() > end, 10_000)
            cursor = connection.execute(checked)
            rows = cursor.fetchmany(limit + 1)
            return QueryResult(
                [column[0] for column in cursor.description],
                [list(row) for row in rows[:limit]],
                truncated=len(rows) > limit,
            )
        except (sqlite3.Error, OverflowError) as error:
            raise CombineError(str(error)) from error
        finally:
            connection.close()


def _to_sqlite(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int) and abs(value) >= 2**63:
        return float(value)
    return value
