"""Decides whether SQL written by the LLM may run.

The rule is "allow what is known", never "block what is bad":

1. The text must parse as one SELECT.
2. Every syntax element and function must be on a list below.
3. Every table and column is resolved against the tables this user may see. Anything
   else (other tables, hidden columns, system columns) does not resolve and is rejected.
4. The SQL that runs is generated from the checked syntax tree. `*` is already expanded
   to visible columns, so what was checked is exactly what runs.

The read-only login, the read-only transaction and the timeout are separate layers.
"""

from collections.abc import Iterable

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope
from sqlglot.schema import MappingSchema

from dbchat.connectors.base import Table

MAX_SQL_LENGTH = 10_000

# Names of SQLGlot node classes.
ALLOWED_SYNTAX = set(
    """
    Select Union Except Intersect Subquery With CTE From Join Table TableAlias Lateral Values
    Tuple Identifier Alias Column Star Where Group Having Order Ordered Limit Offset Fetch
    Distinct Window WindowSpec Filter WithinGroup Cube Rollup GroupingSets
    Literal Boolean Null Paren Interval IntervalSpan Var DataType DataTypeParam
    Case If Cast And Or Not EQ NEQ GT GTE LT LTE Is In Between Like ILike SimilarTo
    RegexpLike RegexpILike Escape Exists Any All NullSafeEQ NullSafeNEQ
    Add Sub Mul Div Mod Neg DPipe AtTimeZone JSONExtract JSONExtractScalar JSONPath
    JSONPathRoot JSONPathKey JSONPathSubscript National LimitOptions
""".split()
)

ALLOWED_FUNCTIONS = set(
    """
    Count CountIf Sum Avg Min Max Stddev StddevSamp StddevPop Variance VariancePop Corr
    Median PercentileCont PercentileDisc Mode GroupConcat ArrayAgg LogicalAnd LogicalOr
    RowNumber Rank DenseRank PercentRank CumeDist Ntile Lag Lead FirstValue LastValue NthValue
    Coalesce Nullif Greatest Least Abs Round Ceil Floor Sqrt Pow Exp Ln Log Sign Trunc
    Lower Upper Initcap Length Trim Concat ConcatWs Substring Left Right Replace SplitPart
    StrPosition RegexpReplace Reverse
    CurrentDate CurrentTimestamp CurrentTime Localtimestamp Extract DateTrunc TimestampTrunc
    TimeToStr StrToDate StrToTime ToChar ToNumber Date Age MakeInterval
    ExplodingGenerateSeries GenerateSeries
    Year Quarter Month Week WeekOfYear Day DayOfMonth DayOfWeek DayOfYear Hour Minute Second
    DateAdd DateSub DateDiff TimestampDiff TimestampAdd LastDay Dayname Monthname DateFromParts
    TsOrDsToDate TsOrDsToTimestamp TimeStrToTime CurrentDatetime IntDiv Convert
""".split()
)

# Functions that SQLGlot has no class for.
ALLOWED_OTHER_FUNCTIONS = set(
    """
    date_part age to_date to_char ltrim rtrim btrim
    now isnull datename datepart eomonth charindex choose format
""".split()
)

# Names in these databases ignore upper and lower case.
CASE_INSENSITIVE = {"mysql", "tsql", "sqlite"}

# Cast targets. Leaves out regclass and similar types, which read the system catalog.
ALLOWED_TYPES = set(
    """
    BOOLEAN SMALLINT INT BIGINT DECIMAL FLOAT DOUBLE TEXT VARCHAR CHAR DATE TIME TIMESTAMP
    TIMESTAMPTZ INTERVAL UUID
    TINYINT BIT MONEY SMALLMONEY NCHAR NVARCHAR DATETIME DATETIME2 SMALLDATETIME UBIGINT
""".split()
)


class QueryRejected(Exception):
    """The query may not run. The message is safe to show to the LLM and the user."""


def validate_sql(
    sql: str, tables: Iterable[Table], default_schema: str, dialect: str = "postgres"
) -> str:
    """Return the SQL to run, or raise QueryRejected.

    `tables` is what this user may see: no forbidden tables, no hidden columns.
    """
    # The checks use `visible`: {table: {column: real name}}. The dict keeps the column order,
    # which SELECT * depends on.
    fold = str.lower if dialect in CASE_INSENSITIVE else str
    tables = list(tables)
    visible = {fold(t.key): {fold(c.name): c.name for c in t.columns} for t in tables}
    default_schema = fold(default_schema)
    try:
        if len(visible) < len(tables):
            raise QueryRejected("Two tables have the same name except for upper and lower case.")
        tree = _parse(sql, dialect)
        if dialect in CASE_INSENSITIVE:
            for identifier in tree.find_all(exp.Identifier):
                identifier.set("this", identifier.this.lower())
        _check_syntax(tree)
        _check_tables_exist(tree, visible, default_schema)
        resolved = _resolve(tree, visible, default_schema, dialect)
        _check_syntax(resolved)
        _check_references(resolved, visible)
        if dialect in CASE_INSENSITIVE:
            _restore_names(resolved, {fold(table.key): table for table in tables}, visible)
        return resolved.sql(dialect=dialect, comments=False)
    except QueryRejected:
        raise
    except RecursionError:
        raise QueryRejected("The query is nested too deeply.") from None
    except SqlglotError as error:
        reason = str(error).splitlines()[0]
        raise QueryRejected(f"The query is not valid: {reason}") from None
    except Exception as error:  # a parser bug must block the query, not let it through
        raise QueryRejected("The query could not be checked. Write it more simply.") from error


def _parse(sql: str, dialect: str) -> exp.Expr:
    if len(sql) > MAX_SQL_LENGTH:
        raise QueryRejected(f"The query is longer than {MAX_SQL_LENGTH} characters.")
    if "\x00" in sql:
        raise QueryRejected("The query contains an invalid character.")
    statements = [statement for statement in sqlglot.parse(sql, read=dialect) if statement]
    if len(statements) != 1:
        raise QueryRejected("Send exactly one SELECT statement.")
    if not isinstance(statements[0], (exp.Select, exp.SetOperation)):
        raise QueryRejected("Only SELECT statements are allowed.")
    return statements[0]


def _check_syntax(tree: exp.Expr) -> None:
    for node in tree.walk():
        kind = type(node).__name__
        if isinstance(node, exp.Anonymous):
            if not isinstance(node.this, str) or node.name.lower() not in ALLOWED_OTHER_FUNCTIONS:
                raise QueryRejected(f"Function {node.name.lower()}() is not allowed.")
        elif kind not in ALLOWED_SYNTAX and kind not in ALLOWED_FUNCTIONS:
            what = "Function" if isinstance(node, exp.Func) else "SQL feature"
            raise QueryRejected(f"{what} '{node.key}' is not allowed.")

        if isinstance(node, exp.DataType):
            name = getattr(node.this, "name", str(node.this))
            if name not in ALLOWED_TYPES:
                raise QueryRejected(f"Type '{name.lower()}' is not allowed.")
        elif isinstance(node, exp.With) and node.args.get("recursive"):
            raise QueryRejected("WITH RECURSIVE is not allowed.")
        elif isinstance(node, exp.Join) and (node.args.get("method") or "").upper() == "NATURAL":
            raise QueryRejected("NATURAL JOIN is not allowed. Name the join columns.")
        elif isinstance(node, exp.Table) and isinstance(node.this, exp.Identifier):
            # `customers AS c(x, y, z, id)` renames columns by position, so c.id could
            # really be a hidden column.
            if node.args.get("alias") and node.args["alias"].args.get("columns"):
                raise QueryRejected("A table alias must not rename columns.")
        elif isinstance(node, exp.Subquery) and not isinstance(node.this, exp.Query):
            raise QueryRejected("Joins in parentheses are not allowed.")


def _check_tables_exist(tree: exp.Expr, visible: dict, default_schema: str) -> None:
    """Gives the LLM a clear message early. `_check_references` is the real check."""
    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            continue
        if not table.db and table.name.lower() in cte_names:
            continue
        name = table.name if table.this.quoted else table.name.lower()
        schema = table.db or default_schema
        if table.catalog or f"{schema}.{name}".lower() not in {key.lower() for key in visible}:
            raise QueryRejected(
                f"Table '{table.sql()}' is not available. "
                "Use search_collections_or_tables to find tables."
            )


def _resolve(tree: exp.Expr, visible: dict, default_schema: str, dialect: str) -> exp.Expr:
    mapping: dict = {}
    for key, columns in visible.items():
        schema, _, table = key.partition(".")
        mapping.setdefault(schema, {})[table] = dict.fromkeys(columns, "text")
    if dialect in CASE_INSENSITIVE:  # already in lower case
        dialect = f"{dialect}, normalization_strategy=case_sensitive"
    return qualify(
        tree,
        schema=MappingSchema(mapping, dialect=dialect, normalize=False),
        dialect=dialect,
        db=default_schema,
        expand_stars=True,
        validate_qualify_columns=True,
        quote_identifiers=True,
    )


def _check_references(tree: exp.Expr, visible: dict) -> None:
    """Every table and column must point at something visible. Nothing may stay unresolved."""
    checked_tables, checked_columns = set(), set()
    for scope in traverse_scope(tree):
        for node, source in scope.selected_sources.values():
            if isinstance(node, exp.Table) and isinstance(source, Scope) and not node.db:
                checked_tables.add(id(node))  # a CTE, whose own body is another scope
        for column in scope.columns:
            source = scope.sources.get(column.table) if column.table else None
            if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
                if column.name in visible.get(f"{source.db}.{source.name}", ()):
                    checked_columns.add(id(column))
            elif source is not None:
                checked_columns.add(id(column))  # a subquery, CTE, VALUES or generate_series

    for table in tree.find_all(exp.Table):
        if id(table) in checked_tables or not isinstance(table.this, exp.Identifier):
            continue
        if table.catalog or f"{table.db}.{table.name}" not in visible:
            raise QueryRejected(f"Table '{table.name}' is not available.")

    if any(not isinstance(star.parent, exp.Count) for star in tree.find_all(exp.Star)):
        raise QueryRejected("'*' could not be expanded. Name the columns.")

    for column in tree.find_all(exp.Column):
        if id(column) in checked_columns or _is_output_name(column):
            continue
        # Includes whole-row references (SELECT c FROM customers c), which would
        # return hidden columns too.
        raise QueryRejected(f"Column '{column.name}' is not available. Use table.column names.")


def _restore_names(tree: exp.Expr, tables: dict[str, Table], visible: dict) -> None:
    """Back to the spelling in the database, which can matter there."""
    for scope in traverse_scope(tree):
        for column in scope.columns:
            source = scope.sources.get(column.table)
            if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
                names = visible[f"{source.db}.{source.name}".lower()]
                column.this.set("this", names[column.name.lower()])
    for node in tree.find_all(exp.Table):
        if isinstance(node.this, exp.Identifier) and node.db:
            table = tables[f"{node.db}.{node.name}".lower()]
            node.this.set("this", table.name)
            node.args["db"].set("this", table.schema)


def _is_output_name(column: exp.Column) -> bool:
    """True for a bare `total` in ORDER BY or DISTINCT ON when it is a column of the result."""
    if column.table or not isinstance(column.parent, (exp.Ordered, exp.Tuple)):
        return False
    clause = column.parent.parent  # Order or Distinct, the only places this is allowed
    if not isinstance(clause, (exp.Order, exp.Distinct)):
        return False
    query = clause.parent
    return isinstance(query, exp.Query) and column.name in query.named_selects
