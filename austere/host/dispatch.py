"""Transport-independent JSON-RPC 2.0 request handling for the host."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from austere.api import (
    AustereAPIError,
    AustereConfigurationError,
    AustereExecutionError,
    AusterePersistenceError,
    AustereRunNotFoundError,
    AustereStateError,
)
from austere.host import protocol

logger = logging.getLogger(__name__)

_ENVELOPE_KEYS = frozenset({"jsonrpc", "id", "method", "params"})


@dataclass(frozen=True)
class Reply:
    """A result plus a callback run right after the response is queued.

    Lets turn.start guarantee its response precedes the turn's events.
    """

    result: dict[str, Any]
    then: Callable[[], None]


Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any] | Reply]]


class Outbound(Protocol):
    """Where protocol messages go; the transport owns ordering and delivery."""

    def send(self, message: dict[str, Any]) -> None: ...


class RpcError(Exception):
    def __init__(self, reason: str, message: str, **data: Any) -> None:
        if reason not in protocol.ERROR_CODES:
            raise ValueError(f"unknown error reason: {reason}")
        super().__init__(message)
        self.reason = reason
        self.data = data


def error_message(request_id: Any, reason: str, message: str, **data: Any) -> dict[str, Any]:
    return {
        "jsonrpc": protocol.JSONRPC_VERSION,
        "id": request_id,
        "error": {"code": protocol.ERROR_CODES[reason], "message": message, "data": {"reason": reason, **data}},
    }


def result_message(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": protocol.JSONRPC_VERSION, "id": request_id, "result": result}


def event_message(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": protocol.JSONRPC_VERSION, "method": method, "params": params}


def rpc_error_from(exc: AustereAPIError) -> RpcError:
    if isinstance(exc, AustereRunNotFoundError):
        return RpcError("run_not_found", str(exc))
    if isinstance(exc, AusterePersistenceError):
        return RpcError("persistence_error", str(exc))
    if isinstance(exc, AustereConfigurationError):
        return RpcError("configuration_error", str(exc))
    if isinstance(exc, AustereStateError):
        return RpcError("state_error", str(exc))
    if isinstance(exc, AustereExecutionError):
        return RpcError("execution_error", str(exc), code=exc.code)
    return RpcError("internal_error", str(exc))


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) or (type(value) is int)


class Dispatcher:
    """Parses lines, validates params and runs each request in its own task.

    Running every request concurrently keeps slow commands (model.set,
    task.kill, session.close) from blocking turn.stop or interaction.respond.
    """

    def __init__(self, outbound: Outbound) -> None:
        self._outbound = outbound
        self._handlers: dict[str, Handler] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def register(self, method: str, handler: Handler) -> None:
        if method not in protocol.METHODS:
            raise ValueError(f"method is not part of the protocol: {method}")
        self._handlers[method] = handler

    @property
    def methods(self) -> list[str]:
        return sorted(self._handlers)

    def reject(self, request_id: Any, reason: str, message: str, **data: Any) -> None:
        self._outbound.send(error_message(request_id, reason, message, **data))

    def submit(self, line: bytes | str) -> None:
        """Handle one received line; errors that need no handler are answered at once."""
        try:
            message = json.loads(line)
        except (ValueError, UnicodeDecodeError) as exc:
            self.reject(None, "parse_error", f"invalid JSON: {exc}")
            return
        if isinstance(message, list):
            self.reject(None, "invalid_request", "batch requests are not supported")
            return
        if not isinstance(message, dict):
            self.reject(None, "invalid_request", "a request must be a JSON object")
            return
        request_id = message.get("id")
        if "id" not in message:
            self.reject(None, "invalid_request", "notifications are not accepted; every request needs an id")
            return
        if not _valid_id(request_id):
            self.reject(None, "invalid_request", "id must be a string or an integer")
            return
        if message.get("jsonrpc") != protocol.JSONRPC_VERSION:
            self.reject(request_id, "invalid_request", 'jsonrpc must be "2.0"')
            return
        extra = sorted(set(message) - _ENVELOPE_KEYS)
        if extra:
            self.reject(request_id, "invalid_request", f"unknown envelope fields: {extra}")
            return
        method = message.get("method")
        if not isinstance(method, str):
            self.reject(request_id, "invalid_request", "method must be a string")
            return
        handler = self._handlers.get(method)
        if handler is None:
            self.reject(request_id, "method_not_found", f"unknown method: {method}")
            return
        params = message.get("params", {})
        if not isinstance(params, dict):
            self.reject(request_id, "invalid_params", "params must be an object")
            return
        problems = protocol.validate(params, protocol.METHODS[method].params)
        if problems:
            self.reject(request_id, "invalid_params", "; ".join(problems), errors=problems)
            return
        task = asyncio.get_running_loop().create_task(self._run(request_id, method, handler, params))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, request_id: Any, method: str, handler: Handler, params: dict[str, Any]) -> None:
        try:
            result = await handler(params)
        except RpcError as exc:
            self.reject(request_id, exc.reason, str(exc), **exc.data)
        except AustereAPIError as exc:
            error = rpc_error_from(exc)
            self.reject(request_id, error.reason, str(error), **error.data)
        except asyncio.CancelledError:
            self.reject(request_id, "session_closing", f"{method} was canceled because the host is shutting down")
            raise
        except Exception as exc:
            logger.exception("host method %s failed", method)
            self.reject(request_id, "internal_error", f"{method} failed: {type(exc).__name__}: {exc}")
        else:
            if isinstance(result, Reply):
                self._outbound.send(result_message(request_id, result.result))
                result.then()
            else:
                self._outbound.send(result_message(request_id, result))

    async def settle(self, timeout: float) -> None:
        """Let in-flight requests answer (e.g. the session.close reply), then cancel stragglers."""
        tasks = {task for task in self._tasks if task is not asyncio.current_task()}
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
