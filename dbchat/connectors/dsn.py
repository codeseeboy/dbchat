"""Connection strings such as mysql://user:password@host:3306/database?ssl_ca=/path/ca.pem"""

from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote, urlsplit

from dbchat.config import ConfigError


@dataclass(frozen=True)
class Dsn:
    host: str
    port: int
    user: str
    password: str
    database: str
    options: dict[str, str]


def parse_dsn(dsn: str, scheme: str, port: int, options: set[str]) -> Dsn:
    """Errors never contain the string itself, as it holds a password."""
    try:
        parts = urlsplit(dsn)
        found = Dsn(
            parts.hostname or "", parts.port or port, unquote(parts.username or ""),
            unquote(parts.password or ""), unquote(parts.path.strip("/")),
            dict(parse_qsl(parts.query)),
        )  # fmt: skip
    except ValueError:
        raise ConfigError(f"a {scheme} connection string is not valid") from None
    if parts.scheme != scheme or not (found.host and found.user and found.database):
        raise ConfigError(f"use {scheme}://user:password@host:{port}/database")
    if unknown := found.options.keys() - options:
        raise ConfigError(f"unknown option in a {scheme} connection string: {sorted(unknown)}")
    return found
