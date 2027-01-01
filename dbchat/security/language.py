"""What differs between SQL and MongoDB: checking, restricting and filter conditions."""

import json
from collections.abc import Iterable
from typing import Any

from dbchat.config import ConfigError
from dbchat.connectors.base import Table
from dbchat.security import sql_policies
from dbchat.security.mongo_validator import QueryRejected, to_bson, validate_mongo
from dbchat.security.policies import FENCE, MASK, Policy
from dbchat.security.sql_validator import validate_sql


class SQL:
    def __init__(self, dialect: str):
        self.dialect = dialect

    def check(self, query: str, tables: Iterable[Table], default_schema: str) -> str:
        return validate_sql(query, tables, default_schema, self.dialect)

    def restrict(self, query: str, tables: Iterable[Table], policies: dict[str, Policy]) -> str:
        return sql_policies.apply_policies(query, tables, policies, self.dialect)

    def build_filter(self, text: str, attributes: dict[str, Any], default_schema: str) -> Any:
        return sql_policies.build_filter(text, attributes, default_schema, self.dialect)


class Mongo:
    def check(self, query: str, tables: Iterable[Table], default_schema: str) -> str:
        return validate_mongo(query, tables, default_schema)

    def restrict(self, query: str, tables: Iterable[Table], policies: dict[str, Policy]) -> str:
        """Put the row filter, the visible fields and the masks in front of every collection."""
        # This always runs, also without policies, as it is what hides the other fields.
        starts = {table.key: _start(table, policies.get(table.key, Policy())) for table in tables}
        masked = {(key, name) for key, policy in policies.items() for name in policy.masks}

        def rewrite(stages: list[dict[str, Any]]) -> list[dict[str, Any]]:
            result = []
            for stage in stages:
                [(name, body)] = stage.items()
                if name == "$facet":
                    body = {key: rewrite(inner) for key, inner in body.items()}
                elif name == "$unionWith":
                    key = body["coll"]
                    body = {
                        "coll": _short(key),
                        "pipeline": starts[key] + rewrite(body["pipeline"]),
                    }
                elif name == "$lookup":
                    key = body["from"]
                    if (key, body.get("foreignField")) in masked:
                        raise QueryRejected("A masked field cannot be used to join.")
                    pipeline = starts[key] + rewrite(body["pipeline"])
                    body = {**body, "from": _short(key), "pipeline": pipeline}
                result.append({name: body})
            return result

        data = json.loads(query)
        key = data["collection"]
        pipeline = starts[key] + rewrite(data["pipeline"])
        return json.dumps({"collection": key, "pipeline": pipeline}, ensure_ascii=False)

    def build_filter(self, text: str, attributes: dict[str, Any], default_schema: str) -> Any:
        """A $match condition as JSON, where the text ":name" stands for a user attribute."""

        def fill(value: Any) -> Any:
            if isinstance(value, dict):
                return {key: fill(item) for key, item in value.items()}
            if isinstance(value, list):
                return [fill(item) for item in value]
            if isinstance(value, str) and value.startswith(":"):
                if value[1:] not in attributes:
                    raise ConfigError(f"row filter needs the user attribute '{value[1:]}': {text}")
                # $literal is not possible in every place, so refuse what could be an operator.
                if str(attributes[value[1:]]).startswith("$"):
                    raise ConfigError(f"attribute '{value[1:]}' must not start with $")
                return attributes[value[1:]]
            return value

        try:
            condition = json.loads(text)
        except ValueError as error:
            raise ConfigError(f"row filter is not valid JSON: {text}") from error
        if not isinstance(condition, dict) or not condition:
            raise ConfigError(f"row filter must be a JSON object with a condition: {text}")
        condition = fill(condition)
        try:
            to_bson(condition)
        except QueryRejected as error:
            raise ConfigError(f"row filter: {error}") from error
        return condition


def _short(key: str) -> str:
    return key.partition(".")[2]


def _start(table: Table, policy: Policy) -> list[dict[str, Any]]:
    stages: list[dict[str, Any]] = []
    if policy.row_filter:
        stages += [{"$match": policy.row_filter}, {"$limit": FENCE}]
    fields: dict[str, Any] = {
        column.name: _mask(column.name, policy.masks.get(column.name)) for column in table.columns
    }
    fields.setdefault("_id", 0)
    return [*stages, {"$project": fields}]


def _mask(name: str, style: str | None) -> Any:
    if style is None:
        return 1
    if style == "full":
        return {"$literal": MASK}
    text = {"$convert": {"input": f"${name}", "to": "string", "onError": "", "onNull": ""}}
    length = {"$strLenCP": "$$text"}
    end = {"$substrCP": ["$$text", {"$subtract": [length, 4]}, 4]}
    long_enough = {"$cond": [{"$gt": [length, 8]}, {"$concat": [MASK, end]}, MASK]}
    return {"$let": {"vars": {"text": text}, "in": long_enough}}


def get_language(dialect: str) -> SQL | Mongo:
    return Mongo() if dialect == "mongodb" else SQL(dialect)
