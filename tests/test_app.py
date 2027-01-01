"""Everything from HTTP to PostgreSQL, with a scripted LLM instead of a real one."""

import json

import pytest
from fastapi.testclient import TestClient

from dbchat.api.app import create_app
from dbchat.llm.base import LLM, LLMError, LLMResponse, ToolCall
from dbchat.service import Project
from dbchat.store.store import Store

pytestmark = pytest.mark.integration

ADMIN, ANALYST, SUPPORT = (
    {"Authorization": f"Bearer test-{name}"} for name in ("admin", "analyst", "support")
)


class ScriptedLLM(LLM):
    """Plays back the given steps and records what the service sent to the LLM."""

    def __init__(self):
        self.steps, self.requests = [], []

    def complete(self, messages, tools, allow_tool_calls=True):
        self.requests.append(list(messages))
        self.allowed = allow_tool_calls
        step = self.steps.pop(0) if self.steps else "Done."
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            return LLMResponse(step, [], 10, 5)
        return LLMResponse("", [ToolCall("c1", *step)], 10, 5)

    def tool_results(self):
        return [json.loads(m.content) for m in self.requests[-1] if m.role == "tool"]


class Service:
    def __init__(self, config):
        self.llm, self.store = ScriptedLLM(), Store(":memory:")
        self.project = Project(config, self.store, self.llm)
        self.http = TestClient(create_app([self.project], self.store))

    def ask(self, *steps, user=ANALYST, conversation=None, question="q"):
        self.llm.steps = list(steps)
        body = {"message": question, "conversation_id": conversation}
        return self.http.post("/v1/chat", json=body, headers=user)

    def tool(self, tool_name, user=ANALYST, **arguments):
        """The result of one tool call, as the LLM sees it."""
        assert self.ask((tool_name, arguments), user=user).status_code == 200
        return self.llm.tool_results()[0]

    def query(self, sql, user=ANALYST):
        return self.tool("run_query", user, database="shop", query=sql)


@pytest.fixture
def service(shop, demo_config):
    service = Service(demo_config)
    with service.http:
        yield service


@pytest.fixture
def private_service(shop, demo_config):
    """The same project, with send_rows_to_llm switched off."""
    config = demo_config.model_copy(deep=True)
    config.databases["shop"].send_rows_to_llm = False
    service = Service(config)
    with service.http:
        yield service


def test_question_to_answer(service):
    sql = "SELECT country, count(*) AS n FROM customers GROUP BY country ORDER BY country"
    response = service.ask(
        ("list_databases", {}),
        ("search_collections_or_tables", {"database": "shop", "query": "customers by country"}),
        ("get_schema", {"database": "shop", "tables": ["customers"]}),
        ("run_query", {"database": "shop", "query": sql}),
        "There are 15 customers in each country.",
    )
    body = response.json()
    assert response.status_code == 200
    assert body["answer"] == "There are 15 customers in each country."
    assert body["results"][0]["columns"] == ["country", "n"]
    assert dict(body["results"][0]["rows"]) == dict.fromkeys(
        ["Brazil", "Germany", "India", "Japan"], 15
    )
    assert "FROM" in body["results"][0]["query"]
    assert body["usage"] == {"llm_calls": 5, "input_tokens": 50, "output_tokens": 25}
    databases, search, schema, result = service.llm.tool_results()
    assert [d["name"] for d in databases] == ["shop"]
    assert search["tables"][0]["name"] == "public.customers"
    assert "password_hash" not in json.dumps(schema)
    assert result["rows"][0] == ["Brazil", 15]


def test_login_is_required(service):
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic x"}):
        assert service.http.get("/v1/databases", headers=headers).status_code == 401
        chat = service.http.post("/v1/chat", json={"message": "q"}, headers=headers)
        assert chat.status_code == 401


def test_every_tool_checks_permissions(service):
    assert "error" in service.query("SELECT * FROM employees")
    assert "error" in service.query("SELECT password_hash FROM customers", ADMIN)
    assert "error" in service.query("SELECT * FROM customers", SUPPORT)
    assert "error" in service.tool("get_schema", database="shop", tables=["employees"])
    assert "error" in service.tool("get_schema", SUPPORT, database="shop", tables=["customers"])
    found = service.tool("search_collections_or_tables", database="shop", query="employee salary")
    assert "employees" not in json.dumps(found)
    for name in ("search_collections_or_tables", "get_schema", "run_query"):
        arguments = {"database": "other", "query": "SELECT 1", "tables": ["x"]}
        assert "not available" in service.tool(name, **arguments)["error"]

    assert service.query("SELECT count(*) FROM employees", ADMIN)["rows"] == [[12]]
    schema = service.tool("get_schema", SUPPORT, database="shop", tables=["orders"])
    assert "customers" not in json.dumps(schema["tables"][0]["relationships"])


def test_bad_tool_calls_are_reported_to_the_llm(service):
    assert "Unknown tool" in service.tool("drop_everything")["error"]
    assert "Invalid argument" in service.tool("run_query", database="shop")["error"]
    service.ask(("run_query", None))
    assert "not a valid JSON" in service.llm.tool_results()[0]["error"]


def test_llm_can_correct_itself(service):
    response = service.ask(
        ("run_query", {"database": "shop", "query": "SELECT nope FROM orders"}),
        ("run_query", {"database": "shop", "query": "SELECT count(*) FROM orders"}),
        "300 orders.",
    )
    assert [r["rows"] for r in response.json()["results"]] == [[[300]]]


def test_tool_calls_stop_at_the_limit(service, demo_config):
    steps = [("list_databases", {})] * (demo_config.agent.max_steps - 1)
    assert service.ask(*steps, "Enough.").json()["answer"] == "Enough."
    assert service.llm.allowed is False


def test_rows_stay_away_from_the_llm_when_configured(private_service):
    service = private_service
    response = service.ask(
        ("run_query", {"database": "shop", "query": "SELECT email FROM customers WHERE id = 7"}),
        ("run_query", {"database": "shop", "query": "SELECT email::int FROM customers"}),
    )
    assert response.json()["results"][0]["rows"] == [["customer7@example.com"]]
    sent = "".join(m.content for request in service.llm.requests for m in request)
    assert "@example.com" not in sent  # neither as a row nor in a database error
    assert service.llm.tool_results()[0]["row_count"] == 1
    assert "refused" in service.llm.tool_results()[1]["error"]


def test_row_limit(service):
    response = service.ask(("run_query", {"database": "shop", "query": "SELECT id FROM orders"}))
    result = response.json()["results"][0]
    assert (len(result["rows"]), result["truncated"]) == (200, True)
    seen = service.llm.tool_results()[0]
    assert (len(seen["rows"]), seen["more_rows_exist"]) == (50, True)


def test_everything_is_logged(service):
    body = service.ask(
        ("run_query", {"database": "shop", "query": "DROP TABLE orders"}),
        ("run_query", {"database": "shop", "query": "SELECT 1 / 0"}),
        ("run_query", {"database": "shop", "query": "SELECT count(*) FROM orders"}),
        question="How many orders?",
    ).json()
    log = service.store.audit_entries(body["conversation_id"])
    kinds = [(entry["kind"], entry["status"]) for entry in log]
    assert kinds == [("question", "ok"), ("query", "rejected"), ("query", "error"), ("query", "ok")]
    assert log[0]["text"] == "How many orders?"
    assert log[1]["text"] == "DROP TABLE orders" and log[1]["executed"] is None
    assert log[3]["row_count"] == 1 and log[3]["executed"]
    assert {entry["user"] for entry in log} == {"demo-analyst"}


def test_follow_up_question_gets_the_history(service):
    query = {"database": "shop", "query": "SELECT count(*) FROM orders"}
    first = service.ask(("run_query", query), "300 orders.", question="How many orders?").json()
    second = service.ask("Fine.", conversation=first["conversation_id"], question="And now?")
    assert second.json()["conversation_id"] == first["conversation_id"]
    history = service.llm.requests[-1]
    assert [m.role for m in history] == ["system", "user", "assistant", "user"]
    assert "COUNT(*)" in history[2].content

    page = service.http.get(f"/v1/conversations/{first['conversation_id']}", headers=ANALYST).json()
    assert [m["role"] for m in page["messages"]] == ["user", "assistant"] * 2
    assert page["messages"][1]["queries"][0]["database"] == "shop"


def test_conversations_belong_to_one_user(service):
    body = service.ask("Hi").json()
    url = f"/v1/conversations/{body['conversation_id']}"
    feedback = {"message_id": body["message_id"], "rating": "up"}
    assert service.http.get(url, headers=ANALYST).status_code == 200
    assert service.http.get(url, headers=ADMIN).status_code == 404
    assert service.ask("x", user=ADMIN, conversation=body["conversation_id"]).status_code == 404
    assert service.http.post("/v1/feedback", json=feedback, headers=ADMIN).status_code == 404
    assert service.http.post("/v1/feedback", json=feedback, headers=ANALYST).status_code == 204


def test_llm_failure(service):
    response = service.ask(LLMError("secret detail"))
    assert response.status_code == 502
    assert "secret" not in response.text


def test_admin_sync(service):
    url = "/v1/admin/databases/shop/sync"
    assert service.http.post(url, headers=ANALYST).status_code == 403
    assert service.http.post(url, headers=ADMIN).json() == {"database": "shop", "tables": 5}
    missing = service.http.post("/v1/admin/databases/x/sync", headers=ADMIN)
    assert missing.status_code == 404
