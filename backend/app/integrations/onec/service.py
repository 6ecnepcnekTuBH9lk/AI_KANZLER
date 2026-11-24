import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from threading import BoundedSemaphore, Lock
from typing import Literal

from pydantic import BaseModel

from app.integrations.onec.client import BridgeClient, Call
from app.integrations.onec.config import Connection, OneCSettings
from app.integrations.onec.errors import OneCError

IDENTIFIER = re.compile(r"[^\W\d]\w*(?:\.[^\W\d]\w*)*")
COMPARISONS = frozenset(
    {
        "equal",
        "notEqual",
        "greater",
        "greaterOrEqual",
        "less",
        "lessOrEqual",
        "contains",
        "notContains",
        "inList",
        "notInList",
        "filled",
        "notFilled",
    }
)
MAX_ROWS = 100


def _require_identifier(value: str):
    if not isinstance(value, str) or len(value) > 200 or not IDENTIFIER.fullmatch(value):
        raise OneCError("denied")


def _limited(limit: int):
    if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
        raise OneCError("denied")


@dataclass(frozen=True)
class ReadDataset:
    """A table and explicit projection approved in backend code."""

    table: str
    fields: tuple[str, ...]

    def __post_init__(self):
        _require_identifier(self.table)
        if not isinstance(self.fields, tuple) or not self.fields:
            raise OneCError("denied")
        for field in self.fields:
            _require_identifier(field)


class ConnectionStatus(BaseModel):
    status: Literal["not_configured", "not_checked", "connected", "unavailable"]
    database: str | None = None
    method: Literal["MCP:RSV Data"] = "MCP:RSV Data"
    last_successful_check: datetime | None = None
    error_code: str | None = None
    error: str | None = None


class OneCService:
    """One connection budget for diagnostics and all future backend readers."""

    def __init__(
        self,
        settings: OneCSettings,
        *,
        client: BridgeClient | None = None,
        registered_queries: Mapping[str, str] | None = None,
    ):
        self.settings = settings
        self._client = client or BridgeClient()
        self._slots = BoundedSemaphore(settings.concurrency)
        self._lock = Lock()
        self._closed = False
        self._checked: tuple[Connection, ConnectionStatus] | None = None
        self._verified_connection = None
        if settings.data_reads_verified:
            try:
                self._verified_connection = settings.connection()
            except OneCError:
                # A profile unavailable at startup can be diagnosed after repair.
                # Row reads require a restart with an explicitly verified profile.
                pass
        self._queries = dict(registered_queries or {})
        for query in self._queries.values():
            if (
                not re.match(r"^\s*(?:ВЫБРАТЬ|SELECT)\b", query, flags=re.IGNORECASE)
                or ";" in query
                or re.search(
                    r"\b(?:ПОМЕСТИТЬ|УНИЧТОЖИТЬ|INTO|FOR\s+UPDATE|ДЛЯ\s+ИЗМЕНЕНИЯ)\b", query, re.IGNORECASE
                )
            ):
                raise OneCError("denied")

    def _saved_status(self, connection: Connection):
        if self._checked and self._checked[0] == connection:
            return self._checked[1]
        return ConnectionStatus(status="not_checked", database=connection.database)

    @staticmethod
    def _error_status(error: OneCError, database=None, last_success=None):
        return ConnectionStatus(
            status="not_configured" if error.code == "not_configured" else "unavailable",
            database=database,
            last_successful_check=last_success,
            error_code=error.code,
            error=str(error),
        )

    def status(self) -> ConnectionStatus:
        try:
            connection = self.settings.connection()
        except OneCError as error:
            return self._error_status(error)
        with self._lock:
            return self._saved_status(connection)

    def check(self) -> ConnectionStatus:
        try:
            connection = self.settings.connection()
        except OneCError as error:
            return self._error_status(error)
        try:
            self._call(connection, ("ping", {}), ("config", {}))
        except OneCError as error:
            with self._lock:
                previous = self._saved_status(connection)
                result = self._error_status(error, connection.database, previous.last_successful_check)
                if error.code != "busy":
                    self._checked = connection, result
                return result
        with self._lock:
            result = ConnectionStatus(
                status="connected", database=connection.database, last_successful_check=datetime.now(UTC)
            )
            self._checked = connection, result
            return result

    def configuration(self) -> dict:
        return self._read_tool("config", {})

    def metadata(self, *, find: str | None = None) -> dict:
        if find is not None and (not isinstance(find, str) or not find.strip() or len(find) > 80):
            raise OneCError("denied")
        return self._read_tool("describe", {"find": find} if find is not None else {})

    def structure(self, object_name: str) -> dict:
        _require_identifier(object_name)
        return self._read_tool("get_structure", {"object": object_name})

    def query(
        self,
        dataset: ReadDataset,
        *,
        limit: int = 10,
        offset: int = 0,
        filters: tuple[dict, ...] = (),
        period: date | None = None,
    ) -> dict:
        _limited(limit)
        if not isinstance(dataset, ReadDataset) or type(offset) is not int or offset < 0:
            raise OneCError("denied")
        for rule in filters:
            if (
                not isinstance(rule, dict)
                or set(rule) - {"field", "comparison", "value"}
                or rule.get("field") not in dataset.fields
                or not isinstance(rule.get("comparison", "equal"), str)
                or rule.get("comparison", "equal") not in COMPARISONS
            ):
                raise OneCError("denied")
        arguments = {"table": dataset.table, "fields": list(dataset.fields), "limit": limit, "offset": offset}
        if filters:
            arguments["filters"] = list(filters)
        if period is not None:
            if type(period) is not date:
                raise OneCError("denied")
            arguments["period"] = period.isoformat()
        return self._bounded_result(self._read_tool("query", arguments), limit)

    def execute_registered(self, key: str, *, parameters: dict | None = None, limit: int = 10) -> dict:
        _limited(limit)
        if key not in self._queries:
            raise OneCError("denied")
        data = self._read_tool(
            "execute_query", {"query": self._queries[key], "parameters": parameters or {}, "limit": limit}
        )
        return self._bounded_result(data, limit)

    @staticmethod
    def _bounded_result(data, limit):
        rows = data.get("Строки")
        if not isinstance(rows, list) or len(rows) > limit or any(not isinstance(row, dict) for row in rows):
            raise OneCError("protocol")
        return data

    def _read_tool(self, name, arguments):
        (result,) = self._call(self.settings.connection(), (name, arguments))
        return result

    def _call(self, connection: Connection, *calls: Call):
        if connection != self._verified_connection and any(
            name in {"query", "execute_query"} for name, _ in calls
        ):
            raise OneCError("read_not_verified")
        with self._lock:
            if self._closed:
                raise OneCError("unavailable")
            if not self._slots.acquire(blocking=False):
                raise OneCError("busy")
        try:
            return self._client.call(connection, self.settings.timeout, calls)
        finally:
            self._slots.release()

    def close(self):
        with self._lock:
            self._closed = True
