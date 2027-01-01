"""The 4 tools. Each one sees only what the user's role may see."""

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from dbchat.agent.results import CombineError, Limits, Results
from dbchat.catalog.catalog import Catalog, search_tables
from dbchat.config import RESULTS_DATABASE, ConfigError, RoleConfig
from dbchat.connectors.base import ConnectorError, QueryResult, Table
from dbchat.llm.base import ToolCall, ToolSpec
from dbchat.security.language import get_language
from dbchat.security.permissions import visible_tables
from dbchat.security.policies import Policy, mark_masked, policies_for
from dbchat.security.sql_validator import QueryRejected
from dbchat.store.store import Store

log = logging.getLogger(__name__)

MAX_CELL_LENGTH = 500  # longer text is cut before it goes to the LLM
MAX_SCHEMA_TABLES = 10


MONGODB_QUERY = """\
Run one read-only query. The user sees the result as a table.
For a SQL database, query is one SELECT statement in its dialect.
For a mongodb database, query is JSON text with an aggregation pipeline, for example:
{"collection": "orders", "pipeline": [{"$match": {"placed": {"$gte": {"$date": \
"2025-01-01T00:00:00Z"}}}}, {"$group": {"_id": "$status", "orders": {"$sum": 1}}}]}
A schema name with a dot, such as items.price, is a nested field. If the type of items is a list, \
use $unwind first.
Comparisons with text are case-sensitive. If the schema does not say how a value is written, first \
run a $group on that field to see its values."""


COMBINE_RESULTS = """
To combine databases, first run one query on each. Every result gets a name, such as r1. Then call \
run_query with database "results" and one SQLite SELECT, for example:
SELECT r2.name, r1.tickets FROM r1 JOIN r2 ON r2.id = r1.customer_id ORDER BY r1.tickets DESC
Select the join key in each query and do not use LIMIT there, as missing rows make the join wrong. \
Never match rows of different results yourself. The names are valid only for the current question."""


class ToolError(Exception):
    """A problem the LLM is told about, so that it can try something else."""


@dataclass(frozen=True)
class RequestContext:
    project: str
    user: str
    conversation_id: str
    message_id: str


@dataclass
class ShownResult:
    """A query result for the user. Never sent to the LLM in this form."""

    database: str
    query: str
    result: QueryResult


class ListDatabases(BaseModel):
    """List the databases that the user can access."""


class SearchTables(BaseModel):
    """Find tables that are relevant to a question. Search with short English keywords."""

    database: str
    query: str = Field(description="Keywords, for example: customer orders")


class GetSchema(BaseModel):
    """Get columns, types, keys and relationships. Call this before writing a query."""

    database: str
    tables: list[str] = Field(
        min_length=1, max_length=MAX_SCHEMA_TABLES, description="Names as returned by the search"
    )


class RunQuery(BaseModel):
    """Run one read-only SELECT. The user sees the result as a table."""

    database: str
    query: str = Field(description="One SELECT statement in the database's SQL dialect")


@dataclass
class Toolbox:
    """The tools, bound to one user and one question."""

    catalogs: dict[str, Catalog]
    role: RoleConfig
    store: Store
    context: RequestContext
    attributes: dict[str, str | int] = field(default_factory=dict)
    combine_row_limit: int = 5000
    shown: list[ShownResult] = field(default_factory=list)
    results: Results = field(default_factory=Results)

    def __post_init__(self):
        self._tools: dict[str, tuple[type[BaseModel], Callable[[Any], Any]]] = {
            "list_databases": (ListDatabases, lambda _: self.list_databases()),
            "search_collections_or_tables": (SearchTables, self._search),
            "get_schema": (GetSchema, self._get_schema),
            "run_query": (RunQuery, self._run_query),
        }

    def specs(self) -> list[ToolSpec]:
        specs = []
        for name, (model, _) in self._tools.items():
            schema = model.model_json_schema()
            description = schema.pop("description")
            schema.setdefault("properties", {})
            if name == "run_query" and self._uses_mongodb():
                description = MONGODB_QUERY
                schema["properties"]["query"]["description"] = "SQL or JSON, see above"
            if name == "run_query" and self._can_combine():
                description += COMBINE_RESULTS
            specs.append(ToolSpec(name, description, schema))
        return specs

    def _can_combine(self) -> bool:
        return sum(1 for tables in self.role.databases.values() if tables) > 1

    def _uses_mongodb(self) -> bool:
        return any(self.catalogs[name].config.type == "mongodb" for name in self.role.databases)

    def call(self, call: ToolCall) -> str:
        """Run a tool call and return JSON for the LLM. Problems come back as {"error": …}."""
        try:
            if call.name not in self._tools:
                raise ToolError(f"Unknown tool '{call.name}'.")
            if call.arguments is None:
                raise ToolError("The arguments are not a valid JSON object.")
            model, run = self._tools[call.name]
            try:
                arguments = model.model_validate(call.arguments)
            except ValidationError as error:
                first = error.errors()[0]
                where = ".".join(map(str, first["loc"]))
                raise ToolError(f"Invalid argument '{where}': {first['msg']}") from error
            output = run(arguments)
        except ToolError as error:
            output = {"error": str(error)}
        return json.dumps(output, ensure_ascii=False)

    # Tools

    def list_databases(self) -> list[dict[str, Any]]:
        return [
            {
                "name": name,
                "type": self.catalogs[name].config.type,
                "description": self.catalogs[name].config.description,
            }
            for name, tables in self.role.databases.items()
            if tables
        ]

    def _search(self, arguments: SearchTables) -> dict[str, Any]:
        tables = self._visible(arguments.database)
        found = search_tables(tables, arguments.query)
        output: dict[str, Any] = {
            "tables": [{"name": t.key, "description": t.description} for t in found]
        }
        if not found:
            output["note"] = "No match. These are the available tables, at most 50."
            output["tables"] = [{"name": t.key, "description": t.description} for t in tables[:50]]
        return output

    def _get_schema(self, arguments: GetSchema) -> dict[str, Any]:
        config = self.catalogs[self._allowed(arguments.database)].config
        tables = {table.key: table for table in self._visible(arguments.database)}
        output = []
        for name in arguments.tables:
            table = tables.get(config.table_key(name))
            if table is None:
                raise ToolError(f"Table '{name}' is not available.")
            output.append(_describe(table))
        return {"tables": output}

    def _run_query(self, arguments: RunQuery) -> dict[str, Any]:
        audit_id = self.store.audit_start(
            **vars(self.context),
            kind="query",
            database=arguments.database,
            text=arguments.query,
        )
        started = time.monotonic()
        checked = sql = None
        policies: dict[str, Policy] = {}
        limits = None
        try:
            if arguments.database == RESULTS_DATABASE and self._can_combine():
                checked, limits = self.results.check(arguments.query)
                sql = checked
                result = self.results.execute(sql, max(limits.rows, self.combine_row_limit))
            else:
                catalog = self.catalogs[self._allowed(arguments.database)]
                language = get_language(catalog.connector.dialect)
                tables = self._visible(arguments.database)
                policies = self._policies(arguments.database)
                checked = language.check(arguments.query, tables, catalog.config.schemas[0])
                sql = language.restrict(checked, tables, policies)
                limits = Limits.of(catalog.config)
                rows = max(limits.rows, self.combine_row_limit) if self._can_combine() else None
                result = catalog.connector.execute(sql, rows)
        except (QueryRejected, ToolError) as error:
            self.store.audit_finish(audit_id, "rejected", error=str(error))
            raise ToolError(str(error)) from error
        except (ConnectorError, CombineError) as error:
            self.store.audit_finish(
                audit_id, "error", executed=sql, duration_ms=_elapsed(started), error=str(error)
            )
            # Database messages can quote values, such as: invalid input for type integer: "…"
            open_error = limits.send_rows_to_llm and not policies
            public = getattr(error, "public", "The results could not be combined.")
            raise ToolError(str(error) if open_error else public) from error
        except Exception as error:
            self.store.audit_finish(audit_id, "error", executed=sql, error=type(error).__name__)
            raise

        shown = QueryResult(
            result.columns,
            result.rows[: limits.rows],
            truncated=result.truncated or len(result.rows) > limits.rows,
        )
        self.store.audit_finish(
            audit_id, "ok", executed=sql, shown=checked, row_count=len(shown.rows),
            duration_ms=_elapsed(started),
        )  # fmt: skip
        self.shown.append(ShownResult(arguments.database, checked, shown))
        output: dict[str, Any] = {"columns": shown.columns}
        if self._can_combine():
            output["result"], output["columns"] = self.results.add(result, limits)
        output |= {"row_count": len(shown.rows), "more_rows_exist": shown.truncated}
        if self._can_combine() and shown.truncated and not result.truncated:
            output["note_on_rows"] = (
                f"The user sees {len(shown.rows)} rows. {output['result']} holds all "
                f"{len(result.rows)}."
            )
        if limits.send_rows_to_llm:
            rows = shown.rows[: limits.llm_rows]
            output["rows"] = [[_shorten(value) for value in row] for row in rows]
            output["rows_shown_to_you"] = len(rows)
        else:
            output["note"] = (
                "The user sees the rows, but you are not allowed to. "
                "Say what the table contains and do not state any values."
            )
        return output

    # Permission checks

    def _allowed(self, database: str) -> str:
        if not self.role.databases.get(database):
            raise ToolError(f"Database '{database}' is not available. Use list_databases.")
        return database

    def _visible(self, database: str) -> list[Table]:
        catalog = self.catalogs[self._allowed(database)]
        try:
            tables = catalog.tables()
        except ConnectorError as error:
            log.error("cannot load the tables of %s: %s", database, error)
            raise ToolError(error.public) from error
        except ConfigError as error:
            log.error("%s", error)
            raise ToolError("This database is not available: its setup is wrong.") from error
        policies = self._policies(database)
        if policies.keys() - {table.key for table in tables}:
            log.error("%s: a row filter names a table that does not exist", database)
            raise ToolError("This database is not available: its setup is wrong.")
        return mark_masked(visible_tables(self.role, database, catalog.config, tables), policies)

    def _policies(self, database: str) -> dict[str, Policy]:
        catalog = self.catalogs[database]
        try:
            build_filter = get_language(catalog.connector.dialect).build_filter
            return policies_for(self.role, self.attributes, database, catalog.config, build_filter)
        except ConfigError as error:
            log.error("%s: %s", database, error)
            raise ToolError("This database is not available: its setup is wrong.") from error


def _elapsed(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def _shorten(value: Any) -> Any:
    text = value if isinstance(value, str) else None
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
    if text is not None and len(text) > MAX_CELL_LENGTH:
        return text[:MAX_CELL_LENGTH] + "…"
    return value


def _describe(table: Table) -> dict[str, Any]:
    columns = []
    for column in table.columns:
        described: dict[str, Any] = {"name": column.name, "type": column.type}
        if column.primary_key:
            described["primary_key"] = True
        if column.nullable:
            described["nullable"] = True
        if column.description:
            described["description"] = column.description
        columns.append(described)
    return {
        "name": table.key,
        "description": table.description,
        "columns": columns,
        "relationships": [
            f"({', '.join(key.columns)}) references {key.ref_table}({', '.join(key.ref_columns)})"
            for key in table.foreign_keys
        ],
    }
