import asyncio
import json
import logging
import os
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Thread
from typing import Any

import anyio
from jsonschema.exceptions import SchemaError, ValidationError
from jsonschema.validators import validator_for
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError
from pydantic import ValidationError as ProtocolValidationError
from referencing import Registry
from referencing.exceptions import Unresolvable

from app.integrations.onec.config import Connection
from app.integrations.onec.errors import OneCError, bridge_error

READ_TOOLS = frozenset({"ping", "config", "describe", "get_structure", "query", "execute_query"})
PRIVATE_SESSION = ContextVar("private_onec_session", default=False)
Call = tuple[str, dict[str, Any]]


class _PrivateSessionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not PRIVATE_SESSION.get()


# The pinned MCP SDK logs parse errors on its transport logger and some
# notification errors via the root logger. Restrict only this session's logs.
for _name in (None, "mcp.client.stdio", "client"):
    logging.getLogger(_name).addFilter(_PrivateSessionFilter())


@contextmanager
def _private_stderr():
    """Drain the child pipe, retaining only a diagnostic category."""
    reader, writer = os.pipe()
    category = ["process"]

    def drain():
        tail = b""
        try:
            while chunk := os.read(reader, 4096):
                combined = tail + chunk
                tail = combined[-256:]
                found = bridge_error(combined.decode("utf-8", errors="replace"), category[0])
                if category[0] != "authentication":
                    category[0] = found
        except OSError:
            pass
        finally:
            os.close(reader)

    thread = Thread(target=drain, name="onec-stderr", daemon=True)
    with os.fdopen(writer, "w", encoding="utf-8") as errlog:
        thread.start()
        try:
            yield errlog, category
        finally:
            errlog.close()
            thread.join(timeout=2)


def _failure(error: Exception, startup: str) -> str:
    errors = list(error.exceptions) if isinstance(error, ExceptionGroup) else [error]
    for item in errors:
        if isinstance(item, OneCError):
            return item.code
        if isinstance(item, ExceptionGroup):
            return _failure(item, startup)
        if isinstance(item, TimeoutError):
            return "timeout"
        if isinstance(item, ProtocolValidationError | UnicodeError):
            return "protocol"
        if isinstance(item, McpError):
            if item.error.message == "Connection closed":
                return startup
            return bridge_error(item.error.message, "read" if item.error.code == -32000 else "protocol")
    return startup


def _decode(result: types.CallToolResult, name: str):
    text = [item.text for item in result.content if isinstance(item, types.TextContent)]
    if result.isError:
        raise OneCError(bridge_error(" ".join(text), "read"))
    data = result.structuredContent
    if data is None and len(text) == len(result.content) == 1:
        if name == "ping" and text[0].strip().casefold() == "pong":
            return {"pong": True}
        try:
            data = json.loads(text[0])
        except ValueError:
            raise OneCError("protocol") from None
    if not isinstance(data, dict):
        raise OneCError("protocol")
    if data.get("Ошибка"):
        raise OneCError(bridge_error(str(data["Ошибка"]), "read"))
    return data


def _check_schema(schema: dict, arguments: dict):
    try:
        validator = validator_for(schema)
        validator.check_schema(schema)
        validator(schema, registry=Registry()).validate(arguments)
    except (ValidationError, SchemaError, Unresolvable):
        raise OneCError("tool") from None


class BridgeClient:
    """Run a bounded, short-lived MCP session using the official SDK."""

    def parameters(self, connection: Connection):
        return StdioServerParameters(
            command=str(connection.executable), args=["serve", "--config", str(connection.config)]
        )

    def call(self, connection: Connection, timeout: float, calls: tuple[Call, ...]):
        if any(name not in READ_TOOLS for name, _ in calls):
            raise OneCError("denied")
        token = PRIVATE_SESSION.set(True)
        try:
            with _private_stderr() as (errlog, startup):
                try:
                    # A dedicated event loop also works when the web server uses
                    # the Windows Selector loop, which lacks subprocess support.
                    with asyncio.Runner(
                        loop_factory=asyncio.ProactorEventLoop if sys.platform == "win32" else None
                    ) as runner:
                        return runner.run(self._session(connection, timeout, calls, errlog))
                except Exception as error:  # noqa: BLE001 - external SDK and subprocess boundary
                    code = _failure(error, startup[0])
            # The reader may only have received the failing stderr fragment at EOF.
            raise OneCError(startup[0] if code == "process" else code) from None
        except OSError:
            raise OneCError("process") from None
        finally:
            PRIVATE_SESSION.reset(token)

    async def _session(self, connection, timeout, calls, errlog):
        malformed = anyio.CancelScope()

        async def incoming(message):
            if isinstance(message, Exception):
                malformed.cancel()

        async with (
            stdio_client(self.parameters(connection), errlog=errlog) as (read, write),
            ClientSession(read, write, message_handler=incoming) as session,
        ):
            with anyio.fail_after(timeout), malformed:
                await session.initialize()
                tools = await self._discover(session)
                results = []
                for name, arguments in calls:
                    if name == "ping" and name not in tools:
                        await session.send_ping()
                        results.append({"pong": True})
                        continue
                    if name not in tools:
                        raise OneCError("tool")
                    _check_schema(tools[name], arguments)
                    results.append(_decode(await session.call_tool(name, arguments), name))
                return tuple(results)
            raise OneCError("protocol")

    @staticmethod
    async def _discover(session):
        tools = {}
        cursor = None
        for _ in range(16):
            page = await session.list_tools(params=types.PaginatedRequestParams(cursor=cursor))
            for tool in page.tools:
                if tool.name in READ_TOOLS:
                    if tool.name in tools:
                        raise OneCError("protocol")
                    tools[tool.name] = tool.inputSchema
            cursor = page.nextCursor
            if not cursor:
                return tools
        raise OneCError("protocol")
