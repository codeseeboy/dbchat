"""What a role may see. Everything the tools show or query goes through here."""

from dataclasses import replace

from dbchat.config import DatabaseConfig, RoleConfig
from dbchat.connectors.base import Table


def visible_tables(
    role: RoleConfig, database: str, config: DatabaseConfig, tables: list[Table]
) -> list[Table]:
    """Drop forbidden tables, hidden and unreadable columns, and links to any of them."""
    allowed = role.databases.get(database, [])
    everything = "*" in allowed
    allowed_keys = {config.table_key(name) for name in allowed if name != "*"}
    hidden = config.hidden_keys()

    visible: dict[str, Table] = {}
    for table in tables:
        if not everything and table.key not in allowed_keys:
            continue
        columns = tuple(
            column
            for column in table.columns
            if column.readable and (table.key, column.name) not in hidden
        )
        if columns:
            visible[table.key] = replace(table, columns=columns)

    names = {key: {column.name for column in table.columns} for key, table in visible.items()}
    return [
        replace(
            table,
            foreign_keys=tuple(
                key
                for key in table.foreign_keys
                if names[table.key].issuperset(key.columns)
                and names.get(key.ref_table, set()).issuperset(key.ref_columns)
            ),
        )
        for table in visible.values()
    ]
