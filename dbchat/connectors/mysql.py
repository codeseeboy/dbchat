"""MySQL and MariaDB connector."""

import logging
import re
from collections import defaultdict

import pymysql
from pymysql.cursors import SSCursor

from dbchat.connectors.base import (
    Column,
    Connector,
    ConnectorError,
    ForeignKey,
    QueryResult,
    Table,
    to_json_value,
)
from dbchat.connectors.dsn import parse_dsn

log = logging.getLogger(__name__)

CONNECT_TIMEOUT = 10
READ_RIGHTS = {"USAGE", "SELECT", "SHOW VIEW", "SHOW DATABASES"}
TIMEOUT_ERRORS = {3024, 1969, 1317, 2013}  # 2013: the network timeout, a little later
UNAVAILABLE_ERRORS = {1040, 1044, 1045, 1049, 1203, 1226, 2002, 2003, 2005, 2006}

# The validator reads "x" as text and \\ as an escape. The server must do the same.
SQL_MODE = "ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO"

COLUMNS_SQL = """
SELECT c.table_schema, c.table_name, t.table_comment, t.table_type,
       c.column_name, c.column_type, c.is_nullable = 'YES', c.column_key = 'PRI', c.column_comment
FROM information_schema.columns c
JOIN information_schema.tables t USING (table_schema, table_name)
WHERE c.table_schema IN %s
ORDER BY c.table_schema, c.table_name, c.ordinal_position
"""

FOREIGN_KEYS_SQL = """
SELECT table_schema, table_name, constraint_name, column_name,
       referenced_table_schema, referenced_table_name, referenced_column_name
FROM information_schema.key_column_usage
WHERE table_schema IN %s AND referenced_table_name IS NOT NULL
ORDER BY table_schema, table_name, constraint_name, ordinal_position
"""


def write_rights(grants: list[str]) -> list[str]:
    """Everything in SHOW GRANTS that is more than reading. Roles count, as they can hide rights."""
    found = []
    for grant in grants:
        match = re.match(r"GRANT (.+?) ON .+? TO ", grant, re.IGNORECASE)
        if not match:
            found.append("a role or an unknown grant")
            continue
        rights = re.sub(r"\([^)]*\)", "", match[1])  # SELECT (`id`, `name`)
        found += {right.strip().upper() for right in rights.split(",")} - READ_RIGHTS
        if "WITH GRANT OPTION" in grant.upper():
            found.append("GRANT OPTION")
    return sorted(set(found))


class MySQLConnector(Connector):
    dialect = "mysql"

    def __init__(self, config, dsn):
        super().__init__(config, dsn)
        self._dsn = parse_dsn(dsn, "mysql", 3306, {"ssl_ca"})

    def _run(self, work):
        """Call work(cursor) in a read-only transaction, on a connection of its own."""
        connection = None
        seconds = self.config.timeout_seconds
        try:
            connection = pymysql.connect(
                host=self._dsn.host,
                port=self._dsn.port,
                user=self._dsn.user,
                password=self._dsn.password,
                database=self._dsn.database,
                charset="utf8mb4",
                sql_mode=SQL_MODE,
                connect_timeout=CONNECT_TIMEOUT,
                read_timeout=int(seconds) + 5,
                write_timeout=CONNECT_TIMEOUT,
                cursorclass=SSCursor,
                **({"ssl_ca": ca} if (ca := self._dsn.options.get("ssl_ca")) else {}),
            )
            with connection.cursor() as cursor:
                if "mariadb" in connection.get_server_info().lower():
                    cursor.execute("SET SESSION max_statement_time = %s", [seconds])
                else:
                    cursor.execute("SET SESSION max_execution_time = %s", [int(seconds * 1000)])
                cursor.execute("START TRANSACTION READ ONLY")
            return work(connection.cursor())
        except pymysql.MySQLError as error:
            code = error.args[0] if error.args else 0
            if connection and code in TIMEOUT_ERRORS:
                message = f"The query took longer than {seconds:g} seconds."
                raise ConnectorError(message, message) from error
            if connection is None or code in UNAVAILABLE_ERRORS:
                log.error("database unavailable: %s", error)
                message = "The database is unavailable."
                raise ConnectorError(message, message) from error
            public = f"The database refused the query ({type(error).__name__} {code})."
            raise ConnectorError(str(error.args[-1]), public) from error
        finally:
            if connection:
                connection._force_close()  # close() would first read all remaining rows

    def introspect(self) -> list[Table]:
        def work(cursor):
            results = []
            cursor.execute("SHOW GRANTS FOR CURRENT_USER")
            results.append([row[0] for row in cursor.fetchall()])
            for sql in (COLUMNS_SQL, FOREIGN_KEYS_SQL):
                cursor.execute(sql, [self.config.schemas])
                results.append(cursor.fetchall())
            return results

        grants, column_rows, key_rows = self._run(work)
        if rights := write_rights(grants):
            raise ConnectorError(
                "the login is not read-only: " + ", ".join(rights),
                "This database is not available: its login must be read-only.",
            )

        pairs = defaultdict(list)
        for schema, table, name, column, ref_schema, ref_table, ref_column in key_rows:
            key = (f"{schema}.{table}", name, f"{ref_schema}.{ref_table}")
            pairs[key].append((column, ref_column))
        foreign_keys = defaultdict(list)
        for (table, _, ref_table), columns in pairs.items():
            own, other = zip(*columns, strict=True)
            foreign_keys[table].append(ForeignKey(own, ref_table, other))

        columns, texts = defaultdict(list), {}
        for schema, table, text, kind, name, type_, nullable, is_pk, about in column_rows:
            texts[schema, table] = "" if kind == "VIEW" else text  # the comment of a view is VIEW
            columns[schema, table].append(Column(name, type_, bool(nullable), bool(is_pk), about))
        return [
            Table(schema, name, tuple(cols), texts[schema, name],
                  tuple(foreign_keys[f"{schema}.{name}"]))
            for (schema, name), cols in columns.items()
        ]  # fmt: skip

    def execute(self, query: str, limit: int | None = None) -> QueryResult:
        limit = limit or self.config.row_limit

        def work(cursor):
            cursor.execute(query)
            rows = cursor.fetchmany(limit + 1)
            return QueryResult(
                columns=[column[0] for column in cursor.description or []],
                rows=[[to_json_value(value) for value in row] for row in rows[:limit]],
                truncated=len(rows) > limit,
            )

        return self._run(work)
