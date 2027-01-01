"""Ties a project together: config, LLM, databases and store. The API is a thin layer on top."""

import logging
import time
from dataclasses import dataclass

from dbchat.agent.loop import AgentAnswer, run_agent
from dbchat.agent.tools import RequestContext, ShownResult, Toolbox
from dbchat.catalog.catalog import Catalog
from dbchat.config import ProjectConfig, RoleConfig, UserConfig
from dbchat.connectors import create_connector
from dbchat.llm import create_llm
from dbchat.llm.base import LLM, Message
from dbchat.security.language import get_language
from dbchat.security.policies import policies_for
from dbchat.store.store import Store, new_id

log = logging.getLogger(__name__)


class ConversationNotFound(Exception):
    pass


@dataclass
class ChatReply:
    conversation_id: str
    message_id: str
    answer: AgentAnswer
    results: list[ShownResult]


class Project:
    def __init__(self, config: ProjectConfig, store: Store, llm: LLM | None = None):
        self.config = config
        self.store = store
        self.llm = llm or create_llm(config.llm)
        self.catalogs = {
            name: Catalog(name, database, create_connector(database))
            for name, database in config.databases.items()
        }

        # A broken row filter must stop the start, not the first question.
        for user in config.users:
            for name in self.role(user).databases:
                catalog = self.catalogs[name]
                policies_for(self.role(user), user.attributes, name, catalog.config,
                             get_language(catalog.connector.dialect).build_filter)  # fmt: skip

    def role(self, user: UserConfig) -> RoleConfig:
        return self.config.roles[user.role]

    def list_databases(self, user: UserConfig) -> list[dict]:
        context = RequestContext(self.config.project, user.name, "", "")
        return Toolbox(self.catalogs, self.role(user), self.store, context).list_databases()

    def chat(self, user: UserConfig, question: str, conversation_id: str | None) -> ChatReply:
        project = self.config.project
        if conversation_id is None:
            conversation_id = self.store.create_conversation(project, user.name)
        elif not self.store.owns_conversation(conversation_id, project, user.name):
            raise ConversationNotFound

        history = self._history(conversation_id)
        context = RequestContext(project, user.name, conversation_id, message_id=new_id())
        audit_id = self.store.audit_start(**vars(context), kind="question", text=question)
        started = time.monotonic()
        toolbox = Toolbox(
            self.catalogs, self.role(user), self.store, context, user.attributes,
            self.config.agent.combine_row_limit,
        )  # fmt: skip
        try:
            answer = run_agent(
                self.llm, toolbox, history, question, self.config.agent.max_steps
            )  # fmt: skip
        except Exception as error:
            self.store.audit_finish(audit_id, "error", error=f"{type(error).__name__}: {error}")
            raise

        # Saved together, so a failed question leaves no half conversation behind.
        self.store.add_message(new_id(), conversation_id, "user", question)
        self.store.add_message(context.message_id, conversation_id, "assistant", answer.text)
        duration = round((time.monotonic() - started) * 1000)
        self.store.audit_finish(audit_id, "ok", duration_ms=duration)
        return ChatReply(conversation_id, context.message_id, answer, toolbox.shown)

    def _history(self, conversation_id: str) -> list[Message]:
        """Earlier messages. Answers carry their SQL, so "and last month?" works."""
        limit = self.config.agent.history_messages
        messages = self.store.messages(conversation_id)[-limit:] if limit else []
        queries: dict[str, list[str]] = {}
        for row in self.store.queries(conversation_id):
            queries.setdefault(row["message_id"], []).append(f"[{row['database']}] {row['query']}")
        history = []
        for message in messages:
            content = message["content"]
            if message["id"] in queries:
                content += "\n\nQueries used:\n" + "\n".join(queries[message["id"]])
            history.append(Message(message["role"], content))
        return history

    def close(self) -> None:
        self.llm.close()
        for catalog in self.catalogs.values():
            catalog.connector.close()
