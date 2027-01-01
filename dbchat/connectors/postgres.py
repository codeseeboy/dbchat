"""PostgreSQL connector."""

import logging
from collections import defaultdict

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

from dbchat.connectors.base import (
    Column,
    Connector,
    ConnectorError,
    ForeignKey,
    QueryResult,
    Table,
    to_json_value,
)

log = logging.getLogger(__name__)

CONNECT_TIMEOUT = 10

WRITE_RIGHTS_SQL = """
SELECT 'superuser' FROM pg_roles WHERE rolname = current_user AND rolsuper
UNION ALL
SELECT 'member of ' || r.rolname FROM pg_roles r
WHERE r.rolname IN ('pg_write_all_data', 'pg_write_server_files', 'pg_execute_server_program')
  AND pg_has_role(current_user, r.oid, 'MEMBER')
UNION ALL
(SELECT 'can write to ' || c.oid::regclass::text
 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE c.relkind IN ('r', 'p', 'v', 'f')
   AND n.nspname <> 'information_schema' AND n.nspname NOT LIKE 'pg\\_%'
   AND (has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')
        OR has_any_column_privilege(c.oid, 'INSERT, UPDATE'))
 LIMIT 5)
"""

COLUMNS_SQL = """
SELECT n.nspname, c.relname, coalesce(obj_description(c.oid, 'pg_class'), ''),
       a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
       coalesce(a.attnum = ANY (pk.conkey), false),
       coalesce(col_description(c.oid, a.attnum), ''),
       has_schema_privilege(n.oid, 'USAGE') AND has_column_privilege(c.oid, a.attnum, 'SELECT')
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_constraint pk ON pk.conrelid = c.oid AND pk.contype = 'p'
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') AND NOT c.relispartition
  AND n.nspname = ANY (%s)
ORDER BY n.nspname, c.relname, a.attnum
"""

FOREIGN_KEYS_SQL = """
SELECT n.nspname || '.' || c.relname, rn.nspname || '.' || rc.relname,
       (SELECT array_agg(a.attname::text ORDER BY k.ord)
        FROM unnest(f.conkey) WITH ORDINALITY k(num, ord)
        JOIN pg_attribute a ON a.attrelid = f.conrelid AND a.attnum = k.num),
       (SELECT array_agg(a.attname::text ORDER BY k.ord)
        FROM unnest(f.confkey) WITH ORDINALITY k(num, ord)
        JOIN pg_attribute a ON a.attrelid = f.confrelid AND a.attnum = k.num)
FROM pg_constraint f
JOIN pg_class c ON c.oid = f.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_class rc ON rc.oid = f.confrelid JOIN pg_namespace rn ON rn.oid = rc.relnamespace
WHERE f.contype = 'f' AND f.conparentid = 0 AND n.nspname = ANY (%s)
ORDER BY f.oid
"""


class PostgresConnector(Connector):
    dialect = "postgres"

    def __init__(self, config, dsn):
        super().__init__(config, dsn)
        self._pool = ConnectionPool(
            dsn,
            min_size=0,
            max_size=5,
            open=False,
            timeout=CONNECT_TIMEOUT,
            configure=self._configure,
            check=ConnectionPool.check_connection,
            kwargs={"connect_timeout": CONNECT_TIMEOUT, "application_name": "dbchat"},
        )

    @staticmethod
    def _configure(connection: psycopg.Connection) -> None:
        connection.read_only = True  # every transaction starts with BEGIN READ ONLY

    def _run(self, work):
        """Call work(connection) in a read-only transaction that has the timeout set."""
        try:
            self._pool.open()  # does nothing when it is open already
            with self._pool.connection() as connection:
                connection.execute(
                    "SELECT set_config('statement_timeout', %s, true)",
                    [str(int(self.config.timeout_seconds * 1000))],
                )
                return work(connection)
        except psycopg.errors.QueryCanceled as error:
            message = f"The query took longer than {self.config.timeout_seconds:g} seconds."
            raise ConnectorError(message, message) from error
        except (PoolTimeout, psycopg.OperationalError) as error:
            log.error("database unavailable: %s", error)
            message = "The database is unavailable."
            raise ConnectorError(message, message) from error
        except psycopg.Error as error:
            detail = error.diag.message_primary or type(error).__name__
            public = f"The database refused the query ({type(error).__name__})."
            raise ConnectorError(detail, public) from error

    def introspect(self) -> list[Table]:
        def work(connection):
            return (
                [row[0] for row in connection.execute(WRITE_RIGHTS_SQL)],
                connection.execute(COLUMNS_SQL, [self.config.schemas]).fetchall(),
                connection.execute(FOREIGN_KEYS_SQL, [self.config.schemas]).fetchall(),
            )

        write_rights, column_rows, key_rows = self._run(work)
        if write_rights:
            raise ConnectorError(
                "the login is not read-only: " + ", ".join(write_rights),
                "This database is not available: its login must be read-only.",
            )

        foreign_keys = defaultdict(list)
        for table, ref_table, columns, ref_columns in key_rows:
            foreign_keys[table].append(ForeignKey(tuple(columns), ref_table, tuple(ref_columns)))

        columns, descriptions = defaultdict(list), {}
        for schema, table, table_text, name, type_, nullable, is_pk, text, readable in column_rows:
            descriptions[schema, table] = table_text
            columns[schema, table].append(Column(name, type_, nullable, is_pk, text, readable))
        return [
            Table(schema, name, tuple(cols), descriptions[schema, name],
                  tuple(foreign_keys[f"{schema}.{name}"]))
            for (schema, name), cols in columns.items()
        ]  # fmt: skip

    def execute(self, query: str, limit: int | None = None) -> QueryResult:
        limit = limit or self.config.row_limit

        def work(connection):
            # A server-side cursor accepts only queries that return rows, and it
            # stops the database from sending more of them than we ask for.
            with connection.cursor(name="dbchat") as cursor:
                cursor.execute(query)
                rows = cursor.fetchmany(limit + 1)
                return QueryResult(
                    columns=[column.name for column in cursor.description or []],
                    rows=[[to_json_value(value) for value in row] for row in rows[:limit]],
                    truncated=len(rows) > limit,
                )

        return self._run(work)

    def close(self) -> None:
        self._pool.close()
