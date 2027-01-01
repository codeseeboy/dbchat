"""Checks the accuracy questions themselves: the validator must accept every known-good
query and keep its result. Asking a real LLM is done by `python -m dbchat.evaluate`."""

import pytest
import yaml

from dbchat.evaluate import same_answer
from dbchat.security.permissions import visible_tables
from dbchat.security.sql_validator import validate_sql
from tests.conftest import ROOT

CASES = yaml.safe_load((ROOT / "tests/accuracy/demo.yaml").read_text(encoding="utf-8"))


def test_there_are_20_questions():
    assert len(CASES) == 20


@pytest.mark.integration
@pytest.mark.parametrize("case", CASES, ids=lambda case: case["question"][:50])
def test_known_good_query(case, shop, demo_config):
    role = demo_config.roles["analyst"]
    tables = visible_tables(role, "shop", demo_config.databases["shop"], shop.introspect())
    expected = shop.execute(case["sql"])
    actual = shop.execute(validate_sql(case["sql"], tables, "public"))
    assert expected.rows and not expected.truncated
    assert same_answer(expected, actual, case.get("ordered", False))
