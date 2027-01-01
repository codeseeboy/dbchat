"""Row filters and masking, built into the query that runs.

Each table with a rule is replaced by a subquery that returns only allowed rows and masked
values. The rest of the query works on that, so it cannot compare, sort or count what the user
may not see. The rewriting itself is in sql_policies.py and, for MongoDB, in language.py.
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from dbchat.config import DatabaseConfig, RoleConfig
from dbchat.connectors.base import Table

MASK = "***"
# A limit that never cuts anything. It stops the database from running the user's conditions
# before the row filter, where an error such as "invalid number: 'x'" could reveal a hidden row.
FENCE = 9_223_372_036_854_775_807


@dataclass(frozen=True)
class Policy:
    row_filter: Any = None  # a SQLGlot condition, or the body of a $match
    masks: dict[str, str] = field(default_factory=dict)  # column -> full or last4


def policies_for(
    role: RoleConfig,
    attributes: dict[str, str | int],
    database: str,
    config: DatabaseConfig,
    build_filter: Callable[[str, dict[str, Any], str], Any],
) -> dict[str, Policy]:
    """{table key: Policy} for one user. Raises ConfigError, so a broken rule never means no rule."""
    masks: dict[str, dict[str, str]] = {}
    unmasked = config.column_keys(role.unmasked.get(database, []), "unmasked")
    for name, style in config.masked_columns.items():
        [(table, column)] = config.column_keys([name], "masked_columns")
        if (table, column) not in unmasked:
            masks.setdefault(table, {})[column] = style

    filters = {
        config.table_key(name): build_filter(text, attributes, config.schemas[0])
        for name, text in role.row_filters.get(database, {}).items()
    }
    return {key: Policy(filters.get(key), masks.get(key, {})) for key in masks | filters}


def mark_masked(tables: list[Table], policies: dict[str, Policy]) -> list[Table]:
    """Tell the LLM what it is looking at, so that it does not take *** for data."""
    marked = []
    for table in tables:
        policy = policies.get(table.key, Policy())
        columns = tuple(
            replace(c, type="text", description=f"Masked for this user. {c.description}".strip())
            if c.name in policy.masks
            else c
            for c in table.columns
        )
        text = table.description
        if policy.row_filter:
            text = f"{text} (Only the rows this user may see.)".strip()
        marked.append(replace(table, columns=columns, description=text))
    return marked
