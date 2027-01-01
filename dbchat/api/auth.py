"""Login: an API key for programs, a password and a session token for people."""

import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass

from dbchat.config import ConfigError, UserConfig, require_env
from dbchat.service import Project
from dbchat.store.store import Store

MAX_FAILURES = 5  # wrong passwords for one user from one address
LOCK_SECONDS = 15 * 60
SCRYPT = {"n": 2**14, "r": 8, "p": 5, "dklen": 32}


class TooManyAttempts(Exception):
    pass


@dataclass(frozen=True)
class Caller:
    project: Project
    user: UserConfig


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    return f"scrypt:{salt.hex()}:{hashlib.scrypt(password.encode(), salt=salt, **SCRYPT).hex()}"


def check_password(password: str, stored: str) -> bool:
    salt = bytes.fromhex(stored.split(":")[1])
    return hmac.compare_digest(hash_password(password, salt), stored)


class ApiKeys:
    """Finds the project and user that a key belongs to. Only hashes stay in memory."""

    def __init__(self, projects: Iterable[Project]):
        self._callers: dict[str, Caller] = {}
        for project in projects:
            for user in project.config.users:
                if not user.api_key_env:
                    continue
                digest = _digest(require_env(user.api_key_env))
                if digest in self._callers:
                    raise ConfigError(f"{user.api_key_env}: another user has the same API key")
                self._callers[digest] = Caller(project, user)

    def find(self, key: str) -> Caller | None:
        return self._callers.get(_digest(key))


class Logins:
    def __init__(self, projects: Iterable[Project], store: Store):
        self._store = store
        self._failures: dict[tuple[str, str, str], list[float]] = {}
        self._lock = threading.Lock()
        self._nobody = hash_password(secrets.token_hex())
        self._users: dict[tuple[str, str], tuple[Caller, str]] = {}
        for project in projects:
            for user in project.config.users:
                if not user.password_hash_env:
                    continue
                stored = require_env(user.password_hash_env)
                kind, _, rest = stored.partition(":")
                if kind != "scrypt" or len(rest) != 32 + 1 + 64:
                    raise ConfigError(
                        f"{user.password_hash_env} is not a password hash. "
                        "Make one with: python -m dbchat --hash-password"
                    )
                self._users[project.config.project, user.name] = Caller(project, user), stored

    def login(self, project: str, name: str, password: str, address: str) -> tuple[str, int]:
        """Return a session token and its lifetime in seconds, or raise PermissionError."""
        attempt = (project, name, address)
        now = time.monotonic()
        with self._lock:
            # Counted before the check, so that parallel guesses do not get past the limit.
            self._failures = {
                key: recent
                for key, times in self._failures.items()
                if (recent := [t for t in times if now - t < LOCK_SECONDS])
            }
            failures = self._failures.setdefault(attempt, [])
            if len(failures) >= MAX_FAILURES:
                raise TooManyAttempts
            failures.append(now)

        # An unknown user takes as long as a wrong password, so names cannot be guessed.
        caller, stored = self._users.get((project, name), (None, self._nobody))
        if not check_password(password, stored) or caller is None:
            raise PermissionError
        with self._lock:
            self._failures.pop(attempt, None)

        token = secrets.token_urlsafe(32)
        lifetime = round(caller.project.config.session_hours * 3600)
        self._store.create_session(
            _digest(token), project, name, _digest(stored), time.time() + lifetime
        )
        return token, lifetime

    def find(self, token: str) -> Caller | None:
        session = self._store.session(_digest(token), time.time())
        if session is None:
            return None
        caller, stored = self._users.get((session["project"], session["user"]), (None, ""))
        # A changed password or a removed user ends the session.
        return caller if caller and session["password_tag"] == _digest(stored) else None

    def logout(self, token: str) -> None:
        self._store.delete_session(_digest(token))
