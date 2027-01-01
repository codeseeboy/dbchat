"""Row filters and masking for SQL. See policies.py for the idea."""

from collections.abc import Iterable

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from dbchat.config import ConfigError
from dbchat.connectors.base import Table
from dbchat.security.policies import FENCE, MASK, Policy


def build_filter(
    text: str, attributes: dict[str, str | int], default_schema: str, dialect: str
) -> exp.Expression:
    try:
        # As a query, so that brackets must match and an ORDER BY or a UNION shows up below.
        query = sqlglot.parse_one(f"SELECT 1 FROM t WHERE {text}", read=dialect)
        condition = query.args["where"].this
    except (SqlglotError, KeyError, AttributeError) as error:
        raise ConfigError(f"row filter is not a valid condition: {text}") from error
    if {key for key, value in query.args.items() if value} - {"expressions", "from_", "where"}:
        raise ConfigError(f"row filter must be one condition: {text}")

    for table in condition.find_all(exp.Table):
        if not table.db:
            table.set("db", exp.to_identifier(default_schema))
    for placeholder in list(condition.find_all(exp.Placeholder)):
        name = placeholder.name
        if name not in attributes:
            raise ConfigError(f"row filter needs the user attribute '{name}': {text}")
        placeholder.replace(exp.convert(attributes[name]))
    if condition.find(exp.Parameter, exp.Placeholder):
        raise ConfigError(f"row filter has a parameter that cannot be used: {text}")
    return condition


def apply_policies(
    sql: str, tables: Iterable[Table], policies: dict[str, Policy], dialect: str
) -> str:
    """Rewrite SQL that came from `validate_sql`, where every real table has its schema."""
    if not policies:
        return sql
    columns = {table.key: [column.name for column in table.columns] for table in tables}
    tree = sqlglot.parse_one(sql, read=dialect)
    for table in list(tree.find_all(exp.Table)):
        if not isinstance(table.this, exp.Identifier) or not table.db:
            continue  # a CTE or a function such as generate_series
        key = f"{table.db}.{table.name}"
        policy = policies.get(key)
        if policy:
            table.replace(_restrict(table, columns[key], policy))
    return tree.sql(dialect=dialect)


def _restrict(table: exp.Table, columns: list[str], policy: Policy) -> exp.Subquery:
    query = exp.select(
        *(
            exp.alias_(_mask(name, policy.masks[name]), name, quoted=True)
            if name in policy.masks
            else exp.column(name, quoted=True)
            for name in columns
        )
    ).from_(exp.table_(table.name, db=table.db, quoted=True))
    if policy.row_filter:
        query = query.where(policy.row_filter.copy()).limit(FENCE)
    return query.subquery(exp.to_identifier(table.alias_or_name, quoted=True))


def _mask(name: str, style: str) -> exp.Expression:
    if style == "full":
        return exp.Literal.string(MASK)
    text = exp.cast(exp.column(name, quoted=True), "text")
    return exp.Case(
        ifs=[
            exp.If(
                this=exp.GT(this=exp.Length(this=text), expression=exp.Literal.number(8)),
                true=exp.Concat(
                    expressions=[
                        exp.Literal.string(MASK),
                        exp.Right(this=text.copy(), expression=exp.Literal.number(4)),
                    ]
                ),
            )
        ],
        default=exp.Literal.string(MASK),
    )
