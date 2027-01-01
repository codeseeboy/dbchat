"""Project configuration: one YAML file per project, secrets from the environment."""

import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

RESULTS_DATABASE = "results"  # the name under which run_query joins earlier results


class ConfigError(Exception):
    pass


class _Strict(BaseModel):
    # A misspelled security setting must fail at startup, not be ignored.
    model_config = ConfigDict(extra="forbid")


class LLMConfig(_Strict):
    provider: str
    model: str
    base_url: str | None = None
    base_url_env: str | None = None  # optional variable that replaces base_url if it is set
    api_key_env: str | None = None
    temperature: float = 0.1
    max_tokens: int = 4096
    timeout_seconds: float = 60
    context_tokens: int | None = None  # Ollama only
    extra_body: dict[str, Any] = {}  # provider settings, added to each request as they are

    @model_validator(mode="after")
    def _base_url_from_environment(self):
        if self.base_url_env and (value := os.environ.get(self.base_url_env, "").strip()):
            self.base_url = value
        return self


class AgentConfig(_Strict):
    max_steps: int = Field(8, ge=2, le=30)
    history_messages: int = Field(10, ge=0)
    # Rows kept per query for joins across databases. The user still sees at most row_limit.
    combine_row_limit: int = Field(5000, ge=1, le=50_000)


class DatabaseConfig(_Strict):
    type: str
    description: str = ""
    dsn_env: str
    schemas: list[str] = []  # for MySQL and MongoDB: the name of the database
    send_rows_to_llm: bool = False
    row_limit: int = Field(200, ge=1, le=10_000)
    llm_row_limit: int = Field(50, ge=1)
    timeout_seconds: float = Field(10, gt=0, le=300)
    hidden_columns: list[str] = []
    masked_columns: dict[str, Literal["full", "last4"]] = {}
    table_descriptions: dict[str, str] = {}

    @model_validator(mode="after")
    def _default_schema(self):
        if not self.schemas:
            defaults = {"postgres": ["public"], "sqlserver": ["dbo"]}
            if self.type not in defaults:
                raise ValueError(f"schemas is required for {self.type}: the name of the database")
            self.schemas = defaults[self.type]
        return self

    def table_key(self, name: str) -> str:
        """'orders' -> 'public.orders'. The first schema is the default one."""
        return name if "." in name else f"{self.schemas[0]}.{name}"

    def hidden_keys(self) -> set[tuple[str, str]]:
        """{(table key, column)} for every hidden column."""
        return self.column_keys(self.hidden_columns, "hidden_columns")

    def column_keys(self, entries: Iterable[str], setting: str) -> set[tuple[str, str]]:
        keys = set()
        for entry in entries:
            if self.type == "mongodb":  # a field can contain dots: users.address.city
                for schema in self.schemas:
                    entry = entry.removeprefix(f"{schema}.")
                table, _, column = entry.partition(".")
            else:
                table, _, column = entry.rpartition(".")
            if not table:
                raise ConfigError(f"{setting}: '{entry}' must be table.column")
            keys.add((self.table_key(table), column))
        return keys


class RoleConfig(_Strict):
    admin: bool = False
    databases: dict[str, list[str]] = {}  # database -> tables, or ["*"]
    row_filters: dict[str, dict[str, str]] = {}  # database -> table -> SQL condition
    unmasked: dict[str, list[str]] = {}  # database -> masked columns this role sees in full


class UserConfig(_Strict):
    name: str
    role: str
    api_key_env: str | None = None
    password_hash_env: str | None = None
    attributes: dict[str, str | int] = {}  # used as :name in row filters


class ProjectConfig(_Strict):
    project: str
    llm: LLMConfig
    agent: AgentConfig = AgentConfig()
    databases: dict[str, DatabaseConfig]
    roles: dict[str, RoleConfig]
    users: list[UserConfig]
    session_hours: float = Field(12, gt=0, le=24 * 30)
    allowed_origins: list[str] = []  # other websites that show the widget: https://example.com

    @model_validator(mode="after")
    def _check_references(self):
        if RESULTS_DATABASE in self.databases:
            raise ValueError(f"a database cannot be called '{RESULTS_DATABASE}'")
        for origin in self.allowed_origins:
            if not re.fullmatch(r"https?://[^/*\s]+", origin):
                raise ValueError(f"allowed_origins: '{origin}' must look like https://example.com")
        for role_name, role in self.roles.items():
            for database in role.databases:
                if database not in self.databases:
                    raise ValueError(f"role '{role_name}' uses unknown database '{database}'")
            for setting in ("row_filters", "unmasked"):
                for database in getattr(role, setting):
                    if database not in role.databases:
                        raise ValueError(f"role '{role_name}': {setting} for '{database}'")
            for database, columns in role.unmasked.items():
                config = self.databases[database]
                known = config.column_keys(config.masked_columns, "masked_columns")
                if config.column_keys(columns, "unmasked") - known:
                    raise ValueError(f"role '{role_name}': unmasked names a column without a mask")
        names = [user.name for user in self.users]
        if len(names) != len(set(names)):
            raise ValueError("user names must be unique in a project")
        for user in self.users:
            if user.role not in self.roles:
                raise ValueError(f"user '{user.name}' has unknown role '{user.role}'")
            if not (user.api_key_env or user.password_hash_env):
                raise ValueError(f"user '{user.name}' needs api_key_env or password_hash_env")
        return self


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"environment variable {name} is not set")
    return value


def load_project(path: Path) -> ProjectConfig:
    try:
        return ProjectConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (yaml.YAMLError, ValueError) as error:
        raise ConfigError(f"{path}: {error}") from error


def load_projects(directory: Path) -> dict[str, ProjectConfig]:
    projects: dict[str, ProjectConfig] = {}
    for path in sorted(directory.glob("*.yaml")):
        config = load_project(path)
        if config.project in projects:
            raise ConfigError(f"{path}: project '{config.project}' is defined twice")
        projects[config.project] = config
    if not projects:
        raise ConfigError(f"no project files (*.yaml) in {directory.resolve()}")
    return projects
