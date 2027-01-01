"""HTTP API. Start with: python -m dbchat"""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from dbchat.api.auth import ApiKeys, Caller, Logins, TooManyAttempts
from dbchat.config import ConfigError, load_projects
from dbchat.connectors.base import ConnectorError
from dbchat.llm.base import LLMError
from dbchat.service import ConversationNotFound, Project
from dbchat.store.store import Store

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"  # widget.js is built from the widget folder
PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",
}


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = None


class ResultTable(BaseModel):
    database: str
    query: str
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool


class Usage(BaseModel):
    llm_calls: int
    input_tokens: int
    output_tokens: int


class ChatResponse(BaseModel):
    conversation_id: str
    message_id: str
    answer: str
    results: list[ResultTable]
    usage: Usage


class FeedbackRequest(BaseModel):
    message_id: str
    rating: Literal["up", "down"]
    comment: str = Field("", max_length=2000)


class LoginRequest(BaseModel):
    project: str = Field(max_length=200)
    username: str = Field(max_length=200)
    password: str = Field(min_length=1, max_length=1000)


class LoginResponse(BaseModel):
    token: str
    expires_in: int  # seconds


bearer = HTTPBearer(auto_error=False)


def get_caller(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
) -> Caller:
    caller = None
    if credentials:
        state, secret = request.app.state, credentials.credentials
        caller = state.keys.find(secret) or state.logins.find(secret)
    if caller is None:
        raise HTTPException(401, "Log in or send an API key", {"WWW-Authenticate": "Bearer"})
    return caller


CallerDep = Annotated[Caller, Depends(get_caller)]


def create_app(projects: list[Project] | None = None, store: Store | None = None) -> FastAPI:
    """Without arguments, everything comes from the config directory and the environment."""
    if projects is None or store is None:
        load_dotenv()
        store = Store(os.environ.get("DBCHAT_STORE", "data/dbchat.sqlite3"))
        configs = load_projects(Path(os.environ.get("DBCHAT_CONFIG_DIR", "config")))
        projects = [Project(config, store) for config in configs.values()]

    for project in projects:
        key = project.config.llm.api_key_env
        if key and not os.environ.get(key):
            log.warning("%s is not set: chat will fail in '%s'", key, project.config.project)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        for project in projects:
            project.close()
        store.close()

    app = FastAPI(title="dbchat", lifespan=lifespan)
    origins = {origin for project in projects for origin in project.config.allowed_origins}
    if origins:  # no cookies are used, so allow_credentials stays off
        app.add_middleware(
            CORSMiddleware,
            allow_origins=sorted(origins),
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
        )
    app.state.keys = ApiKeys(projects)
    app.state.logins = Logins(projects, store)

    # Plain "def" endpoints: FastAPI runs them in threads, as database and LLM calls block.

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers=PAGE_HEADERS)

    @app.get("/widget.js", include_in_schema=False)
    def widget() -> FileResponse:
        return FileResponse(STATIC / "widget.js", headers=PAGE_HEADERS)

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/login")
    def login(body: LoginRequest, request: Request) -> LoginResponse:
        address = request.client.host if request.client else ""
        try:
            token, lifetime = app.state.logins.login(
                body.project, body.username, body.password, address
            )
        except TooManyAttempts:
            raise HTTPException(429, "Too many attempts. Try again in 15 minutes.") from None
        except PermissionError:
            log.warning("failed login for '%s' from %s", body.username, address)
            raise HTTPException(401, "Wrong project, user name or password") from None
        return LoginResponse(token=token, expires_in=lifetime)

    @app.post("/v1/logout", status_code=204)
    def logout(
        _: CallerDep, credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)]
    ) -> None:
        app.state.logins.logout(credentials.credentials)

    @app.post("/v1/chat")
    def chat(body: ChatRequest, caller: CallerDep) -> ChatResponse:
        try:
            reply = caller.project.chat(caller.user, body.message, body.conversation_id)
        except ConversationNotFound:
            raise HTTPException(404, "Conversation not found") from None
        except LLMError as error:
            log.error("LLM failure: %s", error)
            raise HTTPException(
                502, "The language model is unavailable. Try again later."
            ) from None
        return ChatResponse(
            conversation_id=reply.conversation_id,
            message_id=reply.message_id,
            answer=reply.answer.text,
            results=[
                ResultTable(
                    database=shown.database,
                    query=shown.query,
                    columns=shown.result.columns,
                    rows=shown.result.rows,
                    truncated=shown.result.truncated,
                )
                for shown in reply.results
            ],
            usage=Usage(
                llm_calls=reply.answer.llm_calls,
                input_tokens=reply.answer.input_tokens,
                output_tokens=reply.answer.output_tokens,
            ),
        )

    @app.get("/v1/conversations/{conversation_id}")
    def conversation(conversation_id: str, caller: CallerDep) -> dict[str, Any]:
        project = caller.project.config.project
        if not store.owns_conversation(conversation_id, project, caller.user.name):
            raise HTTPException(404, "Conversation not found")
        messages = store.messages(conversation_id)
        queries: dict[str, list[dict[str, str]]] = {}
        for row in store.queries(conversation_id):
            queries.setdefault(row.pop("message_id"), []).append(row)
        for message in messages:
            message["queries"] = queries.get(message["id"], [])
        return {"id": conversation_id, "messages": messages}

    @app.get("/v1/databases")
    def databases(caller: CallerDep) -> list[dict[str, str]]:
        return caller.project.list_databases(caller.user)

    @app.post("/v1/admin/databases/{name}/sync")
    def sync(name: str, caller: CallerDep) -> dict[str, Any]:
        if not caller.project.role(caller.user).admin:
            raise HTTPException(403, "Admin role required")
        catalog = caller.project.catalogs.get(name)
        if catalog is None:
            raise HTTPException(404, "Database not found")
        try:
            tables = catalog.sync()
        except (ConnectorError, ConfigError) as error:
            log.error("sync of %s failed: %s", name, error)
            raise HTTPException(502, f"Sync failed: {error}") from None
        return {"database": name, "tables": len(tables)}

    @app.post("/v1/feedback", status_code=204)
    def feedback(body: FeedbackRequest, caller: CallerDep) -> None:
        project = caller.project.config.project
        if not store.owns_answer(body.message_id, project, caller.user.name):
            raise HTTPException(404, "Answer not found")
        store.save_feedback(body.message_id, caller.user.name, body.rating, body.comment)

    return app
