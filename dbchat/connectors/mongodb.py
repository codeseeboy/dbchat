"""MongoDB connector. A query is JSON: {"collection": "shop.orders", "pipeline": [...]}."""

import json
import logging
from collections import Counter, defaultdict
from typing import Any

from bson import Decimal128, ObjectId
from pymongo import MongoClient, ReadPreference
from pymongo.errors import (
    ConfigurationError,
    ConnectionFailure,
    ExecutionTimeout,
    InvalidURI,
    NetworkTimeout,
    OperationFailure,
    PyMongoError,
)

from dbchat.config import ConfigError
from dbchat.connectors.base import (
    Column,
    Connector,
    ConnectorError,
    QueryResult,
    Table,
    to_json_value,
)
from dbchat.security.mongo_validator import to_bson

log = logging.getLogger(__name__)

SAMPLE_SIZE = 500  # documents read per collection to find its fields
MAX_FIELD_DEPTH = 4
MAX_FIELDS = 300
READ_ACTIONS = set(
    """
    changeStream collStats dbHash dbStats find killCursors listCollections listIndexes
    listSearchIndexes listDatabases planCacheRead
""".split()
)
AUTH_ERRORS = {13, 18}  # Unauthorized, AuthenticationFailed

TYPE_NAMES = {
    "str": "text", "int": "integer", "Int64": "integer", "float": "double", "bool": "boolean",
    "datetime": "date", "Decimal128": "decimal", "ObjectId": "objectId", "dict": "object",
}  # fmt: skip


class MongoDBConnector(Connector):
    dialect = "mongodb"

    def __init__(self, config, dsn):
        super().__init__(config, dsn)
        try:
            self._client = MongoClient(
                dsn,
                appname="dbchat",
                connect=False,
                serverSelectionTimeoutMS=10_000,
                connectTimeoutMS=10_000,
                socketTimeoutMS=int(config.timeout_seconds * 1000) + 5000,
                maxPoolSize=5,
                retryWrites=False,
                read_preference=ReadPreference.SECONDARY_PREFERRED,
            )
        except (InvalidURI, ConfigurationError, ValueError):
            # Without the cause, as it can quote the password.
            raise ConfigError("a mongodb connection string is not valid") from None

    def _run(self, work):
        try:
            return work()
        except (ExecutionTimeout, NetworkTimeout) as error:
            message = f"The query took longer than {self.config.timeout_seconds:g} seconds."
            raise ConnectorError(message, message) from error
        except (ConnectionFailure, ConfigurationError) as error:
            log.error("database unavailable: %s", error)
            message = "The database is unavailable."
            raise ConnectorError(message, message) from error
        except OperationFailure as error:
            if error.code in AUTH_ERRORS:
                log.error("database unavailable: %s", error)
                message = "The database is unavailable."
                raise ConnectorError(message, message) from error
            detail = (error.details or {}).get("errmsg", type(error).__name__)
            public = f"The database refused the query (code {error.code})."
            raise ConnectorError(detail, public) from error
        except PyMongoError as error:
            public = f"The database refused the query ({type(error).__name__})."
            raise ConnectorError(str(error), public) from error

    def introspect(self) -> list[Table]:
        return self._run(self._introspect)

    def _introspect(self) -> list[Table]:
        status = self._client.admin.command("connectionStatus", showPrivileges=True)["authInfo"]
        actions = {a for p in status["authenticatedUserPrivileges"] for a in p["actions"]}
        problem = ", ".join(sorted(actions - READ_ACTIONS)[:5])
        if not status["authenticatedUsers"]:
            problem = "there is no login"
        if problem:
            raise ConnectorError(
                f"the login is not read-only: {problem}",
                "This database is not available: its login must be read-only.",
            )

        tables = []
        for schema in self.config.schemas:
            database = self._client[schema]
            for info in database.list_collections(authorizedCollections=True, nameOnly=True):
                name = info["name"]
                if name.startswith("system."):
                    continue
                if "." in name:
                    log.warning("%s: collections with a dot in the name are not supported", name)
                    continue
                sample = database[name].aggregate(
                    [{"$sample": {"size": SAMPLE_SIZE}}],
                    maxTimeMS=int(self.config.timeout_seconds * 1000),
                )
                columns = find_fields(sample)
                if columns:
                    tables.append(Table(schema, name, columns))
        return sorted(tables, key=lambda table: table.key)

    def execute(self, query: str, limit: int | None = None) -> QueryResult:
        data = json.loads(query)
        schema, _, name = data["collection"].partition(".")
        limit = limit or self.config.row_limit
        pipeline = [*to_bson(data["pipeline"]), {"$limit": limit + 1}]

        def work():
            milliseconds = int(self.config.timeout_seconds * 1000)
            with self._client[schema][name].aggregate(pipeline, maxTimeMS=milliseconds) as cursor:
                return list(cursor)

        documents = self._run(work)
        shown = documents[:limit]
        columns = list(dict.fromkeys(key for document in shown for key in document))
        return QueryResult(
            columns=columns,
            rows=[[_to_value(document.get(key)) for key in columns] for document in shown],
            truncated=len(documents) > limit,
        )

    def close(self) -> None:
        self._client.close()


def find_fields(documents: Any) -> tuple[Column, ...]:
    """The fields of sampled documents. A nested field is named by its path: address.city.

    Only the ends of paths are returned. A field that no sampled document has stays invisible.
    """
    types: dict[str, Counter[str]] = defaultdict(Counter)
    in_list: set[str] = set()
    count = 0

    def visit(document: dict[str, Any], prefix: str, depth: int) -> None:
        for key, value in document.items():
            if "." in key or key.startswith("$") or not key:
                continue
            path = prefix + key
            items = value if isinstance(value, list) else [value]
            if isinstance(value, list):
                in_list.add(path)
            types[path]["seen"] += 1
            for item in items[:20]:
                if isinstance(item, dict) and item and depth < MAX_FIELD_DEPTH:
                    visit(item, f"{path}.", depth + 1)
                elif item is not None:
                    kind = type(item).__name__
                    types[path][TYPE_NAMES.get(kind, kind.lower())] += 1

    for document in documents:
        count += 1
        visit(document, "", 1)

    parents = {path.rsplit(".", n)[0] for path in types for n in range(1, path.count(".") + 1)}
    columns = []
    for path, seen in types.items():
        if path in parents:
            continue
        total = seen.pop("seen")
        names = " or ".join(kind for kind, _ in seen.most_common()) or "unknown"
        inside = next((p for p in in_list if path.startswith(f"{p}.")), None)
        if path in in_list:
            names = f"list of {names}"
        columns.append(
            Column(
                path,
                names,
                nullable=total < count,
                primary_key=path == "_id",
                description=f"inside the list {inside}" if inside else "",
            )
        )
    return tuple(columns[:MAX_FIELDS])


def _to_value(value: Any) -> Any:
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, Decimal128):
        return to_json_value(value.to_decimal())
    if isinstance(value, dict):
        return {key: _to_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_to_value(item) for item in value]
    return to_json_value(value)
