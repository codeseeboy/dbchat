"""Accuracy test: ask real questions and compare the rows with those of a known-good query.

python -m dbchat.evaluate tests/accuracy/demo.yaml --project demo --user demo-analyst
"""

import argparse
import itertools
import logging
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from dbchat.config import ConfigError, load_projects
from dbchat.connectors.base import QueryResult
from dbchat.llm.base import LLMError
from dbchat.service import Project
from dbchat.store.store import Store


def _normal(value: Any) -> Any:
    """Ignore differences that do not matter: 33.3333 or 33.33, date or midnight."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    return str(value).strip().removesuffix("T00:00:00")


def same_answer(expected: QueryResult, actual: QueryResult, ordered: bool = False) -> bool:
    """True if `actual` has the expected rows. Column names, column order and extra
    columns do not matter. Row order matters only when `ordered` is set."""
    if len(expected.rows) != len(actual.rows):
        return False
    if not expected.rows:
        return True

    def columns(result: QueryResult) -> list[tuple]:
        return [tuple(map(_normal, column)) for column in zip(*result.rows, strict=True)]

    def arranged(chosen: Any) -> Any:
        rows = list(zip(*chosen, strict=True))
        return rows if ordered else Counter(rows)

    wanted, found = columns(expected), columns(actual)
    target = arranged(wanted)
    candidates = [[c for c in found if Counter(c) == Counter(want)] for want in wanted]
    return any(
        arranged(choice) == target
        for choice in itertools.islice(itertools.product(*candidates), 1000)
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="dbchat.evaluate")
    parser.add_argument("questions", type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--target", type=float, default=0.9, help="share that must be right")
    options = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    load_dotenv()

    store = Store(":memory:")
    try:
        configs = load_projects(Path(os.environ.get("DBCHAT_CONFIG_DIR", "config")))
        if options.project not in configs:
            sys.exit(f"Unknown project '{options.project}'")
        project = Project(configs[options.project], store)
    except ConfigError as error:
        sys.exit(f"Configuration error: {error}")
    user = next((u for u in project.config.users if u.name == options.user), None)
    if user is None:
        sys.exit(f"Unknown user '{options.user}'")

    cases = yaml.safe_load(options.questions.read_text(encoding="utf-8"))
    right = 0
    for number, case in enumerate(cases, 1):
        if "rows" in case:  # for questions across databases
            expected = QueryResult([], case["rows"])
        else:
            expected = project.catalogs[case["database"]].connector.execute(case["sql"])
        problem = ""
        try:
            reply = project.chat(user, case["question"], None)
        except LLMError as error:
            problem = f"LLM error: {error}"
        else:
            if not reply.results:
                problem = f"no query was run. Answer: {reply.answer.text[:200]}"
            elif not same_answer(expected, reply.results[-1].result, case.get("ordered", False)):
                last = reply.results[-1]
                problem = (
                    f"expected {expected.rows[:3]}, got {last.result.rows[:3]}\n      {last.query}"
                )
        right += not problem
        print(f"{'FAIL' if problem else 'ok  '} {number:2} {case['question']}", flush=True)
        if problem:
            print(f"      {problem}", flush=True)

    project.close()
    accuracy = right / len(cases)
    print(f"\n{right} of {len(cases)} right ({accuracy:.0%}), target {options.target:.0%}")
    sys.exit(0 if accuracy >= options.target else 1)


if __name__ == "__main__":
    main()
