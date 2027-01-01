"""What every database type must provide. Add a type here and in `CONNECTORS`."""

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from dbchat.config import DatabaseConfig


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    nullable: bool = True
    primary_key: bool = False
    description: str = ""
    readable: bool = True  # False when the login has no SELECT right on it


@dataclass(frozen=True)
class ForeignKey:
    columns: tuple[str, ...]
    ref_table: str  # table key
    ref_columns: tuple[str, ...]


@dataclass(frozen=True)
class Table:
    schema: str
    name: str
    columns: tuple[Column, ...]
    description: str = ""
    foreign_keys: tuple[ForeignKey, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.schema}.{self.name}"


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]] = field(default_factory=list)
    truncated: bool = False


class ConnectorError(Exception):
    """A database failure.

    `public` is safe to show to anyone. `str(error)` can quote values from the data.
    """

    def __init__(self, detail: str, public: str):
        super().__init__(detail)
        self.public = public


def to_json_value(value: Any) -> Any:
    """Turn a database value into one that JSON can hold."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            return str(value)
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (date, datetime, time, timedelta)):
        return str(value) if isinstance(value, timedelta) else value.isoformat()
    if isinstance(value, (bytes, memoryview)):
        return "<binary>"
    if isinstance(value, dict):
        return {str(key): to_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json_value(item) for item in value]
    return str(value)


class Connector(ABC):
    dialect: str  # SQLGlot dialect, or mongodb. See security/language.py

    def __init__(self, config: DatabaseConfig, dsn: str):
        self.config = config
        self.dsn = dsn

    @abstractmethod
    def introspect(self) -> list[Table]:
        """Read tables and columns. Must fail if the login is able to write."""

    @abstractmethod
    def execute(self, query: str, limit: int | None = None) -> QueryResult:
        """Run a *validated* query, read-only, within the row limit and timeout."""

    def close(self) -> None:
        pass
