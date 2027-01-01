"""Joining results of different databases, and two projects in one service."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from dbchat.agent import results
from dbchat.agent.results import CombineError, Limits, Results
from dbchat.api.app import create_app
from dbchat.config import LLMConfig, ProjectConfig, load_project
from dbchat.connectors.base import QueryResult
from dbchat.security.sql_validator import QueryRejected
from dbchat.service import Project
from dbchat.store.store import Store
from tests.conftest import ROOT
from tests.test_app import ScriptedLLM, Service

OPEN = Limits(rows=200, llm_rows=50, send_rows_to_llm=True)
AGENT = {"Authorization": "Bearer test-helpdesk-agent"}
TICKETS = "SELECT customer_id, count(*) AS tickets FROM tickets GROUP BY customer_id"


def stored(*given, limits=OPEN):
    kept = Results()
    for result in given:
        kept.add(result, limits)
    return kept


def run(kept, sql, limit=100):
    return kept.execute(kept.check(sql)[0], limit)


PEOPLE = QueryResult(["id", "name"], [[1, "Asha"], [2, "Ben"], [3, None]])
COUNTS = QueryResult(["Person", "n"], [[1, 5], [3, 7.5]])


# Without a database


def test_join():
    kept = stored(PEOPLE, COUNTS)
    sql = "SELECT r1.name, r2.n FROM r1 LEFT JOIN r2 ON r2.person = r1.id ORDER BY r1.id"
    assert run(kept, sql).rows == [["Asha", 5], ["Ben", None], [None, 7.5]]
    assert run(kept, "SELECT id FROM r1 WHERE id NOT IN (SELECT person FROM r2)").rows == [[2]]


def test_unusual_columns_and_values():
    odd = QueryResult(
        ['a"b', "count(*)", "COUNT(*)", "", "select"], [[{"x": [1]}, 2**70, True, "it's", "é"]]
    )
    kept = Results()
    name, columns = kept.add(odd, OPEN)
    assert (name, columns) == ("r1", ['a"b', "count(*)", "COUNT(*)_2", "column_4", "select"])
    row = run(kept, 'SELECT "a""b", "count(*)", "COUNT(*)_2", column_4, "select" FROM r1').rows[0]
    assert row == ['{"x": [1]}', float(2**70), 1, "it's", "é"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM r3",
        "SELECT * FROM sqlite_master",
        "SELECT * FROM pragma_table_info('r1')",
        "SELECT load_extension('x')",
        "SELECT readfile('/etc/passwd')",
        "SELECT randomblob(1000000000)",
        "ATTACH DATABASE 'x.db' AS x",
        "PRAGMA table_info(r1)",
        "DROP TABLE r1",
        "INSERT INTO r1 VALUES (1, 'x')",
        "SELECT 1; DROP TABLE r1",
        "SELECT * FROM public.r1",
        "SELECT nothing FROM r1",
    ],
)
def test_attacks_are_rejected(sql):
    with pytest.raises(QueryRejected):
        stored(PEOPLE, COUNTS).check(sql)


def test_no_results_yet():
    with pytest.raises(QueryRejected, match="no results yet"):
        Results().check("SELECT 1")


def test_incomplete_results_are_refused():
    part = QueryResult(["id"], [[1]], truncated=True)
    kept = stored(PEOPLE, part)
    with pytest.raises(QueryRejected, match="r2 is incomplete"):
        kept.check("SELECT count(*) FROM r1 JOIN r2 ON r1.id = r2.id")
    with pytest.raises(QueryRejected, match="r2 is incomplete"):
        kept.check(
            "SELECT count(*) FROM r1 WHERE id IN (WITH x AS (SELECT * FROM r2) SELECT id FROM x)"
        )
    assert kept.check("SELECT count(*) FROM r1")


def test_strictest_limits_apply():
    kept = Results()
    kept.add(PEOPLE, OPEN)
    kept.add(COUNTS, Limits(rows=20, llm_rows=5, send_rows_to_llm=False))
    assert kept.check("SELECT * FROM r1")[1] == OPEN
    joined = kept.check("SELECT r1.name FROM r1 JOIN r2 ON r1.id = r2.person")[1]
    assert joined == Limits(rows=20, llm_rows=5, send_rows_to_llm=False)


def test_endless_query_stops(monkeypatch):
    monkeypatch.setattr(results, "TIMEOUT_SECONDS", 0.3)
    kept = stored(QueryResult(["a"], [[i] for i in range(1000)]))
    started = time.monotonic()
    with pytest.raises(CombineError):
        run(kept, "SELECT sum(a.a * b.a * c.a * d.a) AS s FROM r1 a, r1 b, r1 c, r1 d")
    assert time.monotonic() - started < 5


def test_reserved_name_and_origins(demo_config):
    data = demo_config.model_dump()
    for change in (
        {"databases": data["databases"] | {"results": data["databases"]["shop"]}},
        {"allowed_origins": ["*"]},
        {"allowed_origins": ["https://a.example/path"]},
    ):
        with pytest.raises(ValueError):
            ProjectConfig.model_validate(data | change)


def test_base_url_from_environment(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://elsewhere:1")
    settings = {"provider": "ollama", "model": "m", "base_url": "http://here:1"}
    assert LLMConfig(**settings).base_url == "http://here:1"
    assert LLMConfig(**settings, base_url_env="LLM_BASE_URL").base_url == "http://elsewhere:1"


# With the demo databases


@pytest.fixture
def helpdesk_config(shop):
    return load_project(ROOT / "config" / "helpdesk.yaml").model_copy(deep=True)


@pytest.fixture
def helpdesk(helpdesk_config):
    service = Service(helpdesk_config)
    with service.http:
        yield service


def ask(service, *queries):
    steps = [("run_query", {"database": d, "query": q}) for d, q in queries]
    response = service.ask(*steps, user=AGENT)
    assert response.status_code == 200
    return service.llm.tool_results(), response.json()["results"]


@pytest.mark.integration
def test_question_across_databases(helpdesk):
    seen, shown = ask(
        helpdesk,
        ("helpdesk", TICKETS),
        ("shop", "SELECT id, country FROM customers"),
        ("results", "SELECT r2.country, sum(r1.tickets) AS n FROM r1 JOIN r2 ON r2.id = r1.customer_id GROUP BY r2.country"),
    )  # fmt: skip
    assert [result["result"] for result in seen] == ["r1", "r2", "r3"]
    assert sum(row[1] for row in seen[2]["rows"]) == 120
    assert shown[2]["database"] == "results"
    log = helpdesk.store._read("SELECT * FROM audit_log WHERE kind = 'query' ORDER BY id")
    assert [entry["status"] for entry in log] == ["ok"] * 3 and log[2]["database"] == "results"


@pytest.mark.integration
def test_join_uses_all_rows_but_shows_only_the_limit(helpdesk_config):
    helpdesk_config.databases["shop"].row_limit = 5
    service = Service(helpdesk_config)
    with service.http:
        seen, shown = ask(
            service,
            ("shop", "SELECT id FROM customers"),
            ("results", "SELECT count(*) AS n FROM r1"),
        )
        assert len(seen[0]["rows"]) == len(shown[0]["rows"]) == 5 and shown[0]["truncated"]
        assert "holds all 60" in seen[0]["note_on_rows"]
        assert seen[1]["rows"] == [[60]]
    helpdesk_config.agent.combine_row_limit = 10
    service = Service(helpdesk_config)
    with service.http:
        seen, _ = ask(
            service,
            ("shop", "SELECT id FROM customers"),
            ("results", "SELECT count(*) AS n FROM r1"),
        )
        assert "incomplete" in seen[1]["error"]


@pytest.mark.integration
def test_protection_carries_over_to_joins(helpdesk_config):
    helpdesk_config.databases["shop"].send_rows_to_llm = False
    service = Service(helpdesk_config)
    with service.http:
        seen, shown = ask(
            service,
            ("helpdesk", TICKETS),
            ("shop", "SELECT id, name, email FROM customers"),
            ("results", "SELECT r2.name, r2.email FROM r1 JOIN r2 ON r2.id = r1.customer_id"),
            ("results", "SELECT * FROM r3"),
        )
        assert "rows" in seen[0]
        assert not any("rows" in result for result in seen[1:])
        assert {row[1] for row in shown[2]["rows"]} == {"***"}  # masked before the join
        assert "Customer" not in json.dumps(seen)


@pytest.mark.integration
def test_names_do_not_live_beyond_the_question(helpdesk):
    ask(helpdesk, ("helpdesk", TICKETS))
    seen, _ = ask(helpdesk, ("results", "SELECT * FROM r1"))
    assert "no results yet" in seen[0]["error"]


@pytest.mark.integration
def test_not_offered_with_one_database(shop, demo_config):
    service = Service(demo_config)
    with service.http:
        assert "result" not in service.query("SELECT id FROM customers LIMIT 1")
        answer = service.tool("run_query", database="results", query="SELECT 1")
        assert "not available" in answer["error"]


@pytest.mark.integration
def test_two_projects_in_one_service(helpdesk_config, demo_config):
    helpdesk_config.allowed_origins = ["https://intranet.example.com"]
    store = Store(":memory:")
    projects = [Project(c, store, ScriptedLLM()) for c in (demo_config, helpdesk_config)]
    with TestClient(create_app(projects, store)) as http:

        def login(project):
            body = {
                "project": project,
                "username": "helpdesk-lead",
                "password": "test-helpdesk-password",
            }
            return http.post("/v1/login", json=body)

        assert login("demo").status_code == 401
        lead = {"Authorization": f"Bearer {login('helpdesk').json()['token']}"}
        analyst = {"Authorization": "Bearer test-analyst"}

        def names(user):
            return {d["name"] for d in http.get("/v1/databases", headers=user).json()}

        assert names(lead) == {"helpdesk", "shop"} and names(analyst) == {"shop"}
        chat = http.post("/v1/chat", json={"message": "hi"}, headers=lead).json()
        path = f"/v1/conversations/{chat['conversation_id']}"
        assert http.get(path, headers=lead).status_code == 200
        assert http.get(path, headers=analyst).status_code == 404

        def preflight(origin):
            asked = {"Origin": origin, "Access-Control-Request-Method": "POST"}
            asked["Access-Control-Request-Headers"] = "authorization,content-type"
            return http.options("/v1/chat", headers=asked).status_code

        assert preflight("https://intranet.example.com") == 200
        assert preflight("https://evil.example.com") == 400


@pytest.mark.integration
def test_page_and_widget(helpdesk):
    page = helpdesk.http.get("/")
    assert (
        "/widget.js" in page.text
        and "default-src 'self'" in page.headers["content-security-policy"]
    )
    script = helpdesk.http.get("/widget.js")
    assert script.status_code == 200 and "javascript" in script.headers["content-type"]
