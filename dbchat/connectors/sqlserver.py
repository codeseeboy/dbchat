"""SQL Server connector."""

import logging
import math
from collections import defaultdict

import pymssql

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
TIMEOUT_ERROR = "DB-Lib error message 20003"  # in the text, as the code is often 20047
UNAVAILABLE_ERRORS = {4060, 18456, 18452, 20002, 20004, 20006, 20009, 20047}

# Rights on the whole database that are more than reading, then on single tables.
WRITE_RIGHTS_SQL = """
SELECT permission_name COLLATE DATABASE_DEFAULT FROM fn_my_permissions(NULL, 'DATABASE')
WHERE permission_name NOT IN ('CONNECT', 'SELECT') AND permission_name NOT LIKE 'VIEW %'
UNION ALL
SELECT 'sysadmin' WHERE IS_SRVROLEMEMBER('sysadmin') = 1
UNION ALL
SELECT * FROM (
    SELECT TOP 5 'can write to ' + (s.name + '.' + o.name) COLLATE DATABASE_DEFAULT AS problem
    FROM sys.objects o JOIN sys.schemas s ON s.schema_id = o.schema_id
    CROSS APPLY (SELECT QUOTENAME(s.name) + '.' + QUOTENAME(o.name) AS full_name) f
    WHERE o.type IN ('U', 'V')
      AND 1 IN (HAS_PERMS_BY_NAME(full_name, 'OBJECT', 'INSERT'),
                HAS_PERMS_BY_NAME(full_name, 'OBJECT', 'UPDATE'),
                HAS_PERMS_BY_NAME(full_name, 'OBJECT', 'DELETE'),
                HAS_PERMS_BY_NAME(full_name, 'OBJECT', 'ALTER'))
) t
"""

COLUMNS_SQL = """
SELECT s.name, o.name, CAST(td.value AS nvarchar(max)), c.name,
       ty.name + CASE
           WHEN ty.name IN ('varchar', 'char', 'varbinary')
               THEN '(' + IIF(c.max_length = -1, 'max', CAST(c.max_length AS varchar)) + ')'
           WHEN ty.name IN ('nvarchar', 'nchar')
               THEN '(' + IIF(c.max_length = -1, 'max', CAST(c.max_length / 2 AS varchar)) + ')'
           WHEN ty.name IN ('decimal', 'numeric')
               THEN '(' + CAST(c.precision AS varchar) + ',' + CAST(c.scale AS varchar) + ')'
           ELSE '' END,
       c.is_nullable,
       CASE WHEN EXISTS (
           SELECT 1 FROM sys.index_columns ic
           JOIN sys.indexes i ON i.object_id = ic.object_id AND i.index_id = ic.index_id
           WHERE i.is_primary_key = 1 AND ic.object_id = c.object_id AND ic.column_id = c.column_id
       ) THEN 1 ELSE 0 END,
       CAST(cd.value AS nvarchar(max)),
       HAS_PERMS_BY_NAME(QUOTENAME(s.name) + '.' + QUOTENAME(o.name), 'OBJECT', 'SELECT',
                         c.name, 'COLUMN')
FROM sys.objects o
JOIN sys.schemas s ON s.schema_id = o.schema_id
JOIN sys.columns c ON c.object_id = o.object_id
JOIN sys.types ty ON ty.user_type_id = c.user_type_id
LEFT JOIN sys.extended_properties td
    ON td.major_id = o.object_id AND td.minor_id = 0 AND td.class = 1
    AND td.name = 'MS_Description'
LEFT JOIN sys.extended_properties cd
    ON cd.major_id = o.object_id AND cd.minor_id = c.column_id AND cd.class = 1
    AND cd.name = 'MS_Description'
WHERE o.type IN ('U', 'V') AND s.name IN (%s)
ORDER BY s.name, o.name, c.column_id
"""

FOREIGN_KEYS_SQL = """
SELECT f.object_id,
       OBJECT_SCHEMA_NAME(f.parent_object_id) + '.' + OBJECT_NAME(f.parent_object_id),
       OBJECT_SCHEMA_NAME(f.referenced_object_id) + '.' + OBJECT_NAME(f.referenced_object_id),
       COL_NAME(k.parent_object_id, k.parent_column_id),
       COL_NAME(k.referenced_object_id, k.referenced_column_id)
FROM sys.foreign_keys f JOIN sys.foreign_key_columns k ON k.constraint_object_id = f.object_id
WHERE OBJECT_SCHEMA_NAME(f.parent_object_id) IN (%s)
ORDER BY f.object_id, k.constraint_column_id
"""


class SQLServerConnector(Connector):
    dialect = "tsql"

    def __init__(self, config, dsn):
        super().__init__(config, dsn)
        self._dsn = parse_dsn(dsn, "sqlserver", 1433, {"encryption"})

    def _run(self, work):
        """Call work(cursor) in a transaction that is always rolled back.

        SQL Server has no read-only transaction, so the login check in `introspect` matters more.
        """
        connection = None
        seconds = self.config.timeout_seconds
        try:
            connection = pymssql.connect(
                host=self._dsn.host,
                port=str(self._dsn.port),
                user=self._dsn.user,
                password=self._dsn.password,
                database=self._dsn.database,
                timeout=math.ceil(seconds),
                login_timeout=CONNECT_TIMEOUT,
                appname="dbchat",
                read_only=True,
                autocommit=False,
                encryption=self._dsn.options.get("encryption", "request"),
            )
            return work(connection.cursor())
        except pymssql.Error as error:
            code, detail = _reason(error)
            if connection and (code == 20003 or TIMEOUT_ERROR in str(error)):
                message = f"The query took longer than {math.ceil(seconds)} seconds."
                raise ConnectorError(message, message) from error
            if connection is None or code in UNAVAILABLE_ERRORS:
                log.error("database unavailable: %s", detail)
                message = "The database is unavailable."
                raise ConnectorError(message, message) from error
            public = f"The database refused the query ({type(error).__name__} {code})."
            raise ConnectorError(detail, public) from error
        finally:
            if connection:
                connection.close()  # without a commit, so everything is rolled back

    def introspect(self) -> list[Table]:
        schemas = tuple(self.config.schemas)
        marks = ", ".join(["%s"] * len(schemas))

        def work(cursor):
            results = []
            cursor.execute(WRITE_RIGHTS_SQL)
            results.append([row[0] for row in cursor.fetchall()])
            for sql in (COLUMNS_SQL, FOREIGN_KEYS_SQL):
                cursor.execute(sql.replace("%s", marks), schemas)
                results.append(cursor.fetchall())
            return results

        rights, column_rows, key_rows = self._run(work)
        if rights:
            raise ConnectorError(
                "the login is not read-only: " + ", ".join(rights),
                "This database is not available: its login must be read-only.",
            )

        pairs = defaultdict(list)
        for key_id, table, ref_table, column, ref_column in key_rows:
            pairs[key_id, table, ref_table].append((column, ref_column))
        foreign_keys = defaultdict(list)
        for (_, table, ref_table), columns in pairs.items():
            own, other = zip(*columns, strict=True)
            foreign_keys[table].append(ForeignKey(own, ref_table, other))

        columns, texts = defaultdict(list), {}
        for schema, table, text, name, type_, nullable, is_pk, about, readable in column_rows:
            texts[schema, table] = text or ""
            columns[schema, table].append(
                Column(name, type_, bool(nullable), bool(is_pk), about or "", readable == 1)
            )
        return [
            Table(schema, name, tuple(cols), texts[schema, name],
                  tuple(foreign_keys[f"{schema}.{name}"]))
            for (schema, name), cols in columns.items()
        ]  # fmt: skip

    def execute(self, query: str, limit: int | None = None) -> QueryResult:
        limit = limit or self.config.row_limit

        def work(cursor):
            cursor.execute(f"SET ROWCOUNT {limit + 1}")  # the server stops after these rows
            cursor.execute(query)
            rows = cursor.fetchall()
            return QueryResult(
                columns=[column[0] for column in cursor.description or []],
                rows=[[to_json_value(value) for value in row] for row in rows[:limit]],
                truncated=len(rows) > limit,
            )

        return self._run(work)


def _reason(error: pymssql.Error) -> tuple[int, str]:
    """pymssql wraps (code, b"message") in different ways."""
    arguments = error.args
    while len(arguments) == 1 and isinstance(arguments[0], tuple):
        arguments = arguments[0]
    code = arguments[0] if arguments and isinstance(arguments[0], int) else 0
    detail = arguments[-1] if arguments else ""
    text = detail.decode("utf-8", "replace") if isinstance(detail, bytes) else str(detail)
    return code, text.split("DB-Lib error")[0].strip()
