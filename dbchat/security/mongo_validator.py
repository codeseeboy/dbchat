"""Decides whether a MongoDB query written by the LLM may run.

A query is JSON: {"collection": "orders", "pipeline": [...]}. As with SQL, only stages and
operators on a list are allowed. Hidden fields need no search in the query: each collection is
first reduced to the visible fields, so that no later stage can reach the others.
"""

import json
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId

from dbchat.connectors.base import Table
from dbchat.security.sql_validator import MAX_SQL_LENGTH, QueryRejected

MAX_DEPTH = 40
MAX_STAGES = 30

ALLOWED_STAGES = set(
    """
    $match $project $addFields $set $unset $group $sort $limit $skip $count $unwind
    $sortByCount $bucket $bucketAuto $replaceRoot $replaceWith $setWindowFields $facet
    $lookup $unionWith
""".split()
)

# Leaves out $where, $function and $accumulator, which run JavaScript.
ALLOWED_OPERATORS = set(
    """
    $eq $ne $gt $gte $lt $lte $in $nin $and $or $nor $not $exists $type $regex $options
    $expr $elemMatch $all $size $mod
    $sum $avg $min $max $first $last $push $addToSet $count $stdDevPop $stdDevSamp $median
    $percentile $top $topN $bottom $bottomN $firstN $lastN $minN $maxN $mergeObjects
    $rank $denseRank $documentNumber $shift
    $add $subtract $multiply $divide $abs $ceil $floor $round $trunc $sqrt $pow $exp $ln $log
    $log10 $cond $ifNull $switch $cmp $literal $let
    $concat $toLower $toUpper $substrCP $strLenCP $trim $ltrim $rtrim $split $indexOfCP
    $regexMatch $regexFind $regexFindAll $replaceOne $replaceAll $strcasecmp
    $dateToString $dateFromString $dateTrunc $dateAdd $dateSubtract $dateDiff $dateToParts
    $dateFromParts $year $month $week $isoWeek $isoWeekYear $dayOfMonth $dayOfWeek $dayOfYear
    $isoDayOfWeek $hour $minute $second
    $toString $toInt $toLong $toDouble $toDecimal $toDate $toBool $toObjectId $convert $isNumber
    $map $filter $reduce $arrayElemAt $slice $concatArrays $setUnion $setIntersection
    $setDifference $setIsSubset $isArray $anyElementTrue $allElementsTrue $range $reverseArray
    $sortArray $arrayToObject $objectToArray $zip $indexOfArray $getField
""".split()
)
ALLOWED_VARIABLES = {"ROOT", "CURRENT", "NOW", "REMOVE"}
LOOKUP_KEYS = {"from", "localField", "foreignField", "as", "let", "pipeline"}


def validate_mongo(query: str, tables: Iterable[Table], default_schema: str) -> str:
    """Return the query as JSON, with full collection names, or raise QueryRejected."""
    if len(query) > MAX_SQL_LENGTH:
        raise QueryRejected(f"The query is longer than {MAX_SQL_LENGTH} characters.")
    try:
        data = json.loads(_balance_brackets(query), object_pairs_hook=_no_duplicates)
    except (ValueError, RecursionError):
        raise QueryRejected(
            'The query is not valid JSON. Send {"collection": "…", "pipeline": […]}, with dates as '
            '{"$date": "2025-01-31T00:00:00Z"}.'
        ) from None
    if not isinstance(data, dict) or data.keys() != {"collection", "pipeline"}:
        raise QueryRejected('Send exactly {"collection": "…", "pipeline": […]}.')

    checker = _Checker({table.key: table for table in tables}, default_schema)
    checked = {
        "collection": checker.collection(data["collection"]).key,
        "pipeline": checker.pipeline(data["pipeline"]),
    }
    return json.dumps(checked, ensure_ascii=False)


def _balance_brackets(text: str) -> str:
    """Add missing closing brackets and drop extra ones, which LLMs often miscount.

    Only the result is checked and run, so a wrong guess here cannot get around a check.
    """
    result: list[str] = []
    expected: list[str] = []  # the closing brackets still to come
    in_text = escaped = False
    for char in text:
        if in_text:
            in_text = escaped or char != '"'
            escaped = char == "\\" and not escaped
        elif char == '"':
            in_text = True
        elif char in "{[":
            expected.append("}" if char == "{" else "]")
        elif char in "}]":
            if char not in expected:
                continue
            while (closing := expected.pop()) != char:
                result.append(closing)
        result.append(char)
    return "".join(result + expected[::-1])


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("a key occurs twice")
    return result


class _Checker:
    def __init__(self, tables: dict[str, Table], default_schema: str):
        self._tables = tables
        self._default_schema = default_schema

    def collection(self, name: Any) -> Table:
        if isinstance(name, str):
            table = self._tables.get(name) or self._tables.get(f"{self._default_schema}.{name}")
            if table:
                return table
        raise QueryRejected(
            f"Collection {json.dumps(name)[:100]} is not available. "
            "Use search_collections_or_tables to find collections."
        )

    def pipeline(self, stages: Any) -> list[dict[str, Any]]:
        if not isinstance(stages, list) or len(stages) > MAX_STAGES:
            raise QueryRejected(f"A pipeline must be a list of at most {MAX_STAGES} stages.")
        return [self._stage(stage) for stage in stages]

    def _stage(self, stage: Any) -> dict[str, Any]:
        if not isinstance(stage, dict) or len(stage) != 1:
            raise QueryRejected("Each stage must be an object with exactly one key.")
        [(name, body)] = stage.items()
        if name not in ALLOWED_STAGES:
            raise QueryRejected(f"Stage {name[:100]} is not allowed.")
        if name == "$facet":
            if not isinstance(body, dict):
                raise QueryRejected("$facet must be an object.")
            return {name: {_field(key): self.pipeline(value) for key, value in body.items()}}
        if name == "$unionWith":
            body = {"coll": body} if isinstance(body, str) else body
            if not isinstance(body, dict) or body.keys() - {"coll", "pipeline"}:
                raise QueryRejected("$unionWith needs coll and pipeline.")
            return {
                name: {
                    "coll": self.collection(body.get("coll")).key,
                    "pipeline": self.pipeline(body.get("pipeline", [])),
                }
            }
        if name == "$lookup":
            return {name: self._lookup(body)}
        _check_expression(body)
        return {name: body}

    def _lookup(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict) or body.keys() - LOOKUP_KEYS or "as" not in body:
            raise QueryRejected(f"$lookup accepts only {', '.join(sorted(LOOKUP_KEYS))}.")
        table = self.collection(body.get("from"))
        if ("localField" in body) != ("foreignField" in body):
            raise QueryRejected("$lookup needs localField and foreignField together.")
        checked = {**body, "from": table.key, "pipeline": self.pipeline(body.get("pipeline", []))}
        for key in ("as", "localField", "foreignField"):
            if key in body:
                _field(body[key])
        # The database compares foreignField before the reduction to visible fields.
        if "foreignField" in body and body["foreignField"] not in {c.name for c in table.columns}:
            raise QueryRejected(f"Field {body['foreignField']} is not available.")
        _check_expression(body.get("let", {}))
        return checked


def _field(name: Any) -> str:
    if not isinstance(name, str) or not name or name.startswith("$"):
        raise QueryRejected("A field name must be text that does not start with $.")
    return name


def _check_expression(value: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise QueryRejected("The query is nested too deeply.")
    if isinstance(value, dict):
        if is_special_value(value):
            to_bson(value)
            return
        for key, item in value.items():
            if key.startswith("$") and key not in ALLOWED_OPERATORS:
                raise QueryRejected(f"Operator {key[:100]} is not allowed.")
            _check_expression(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_expression(item, depth + 1)
    elif isinstance(value, str) and value.startswith("$$"):
        name = value[2:].split(".")[0]
        if name[:1].isupper() and name not in ALLOWED_VARIABLES:
            raise QueryRejected(f"Variable $${name[:100]} is not allowed.")


def is_special_value(value: dict[str, Any]) -> bool:
    return value.keys() in ({"$date"}, {"$oid"})


def to_bson(value: Any) -> Any:
    """Turn {"$date": …} and {"$oid": …} into real values."""
    if isinstance(value, list):
        return [to_bson(item) for item in value]
    if not isinstance(value, dict):
        return value
    if not is_special_value(value):
        return {key: to_bson(item) for key, item in value.items()}
    [(kind, text)] = value.items()
    try:
        return ObjectId(text) if kind == "$oid" else datetime.fromisoformat(text)
    except (ValueError, TypeError, InvalidId):
        raise QueryRejected(f"{kind} has an invalid value.") from None
