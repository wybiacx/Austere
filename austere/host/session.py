"""One host session: owns the Client and turns protocol requests into SDK calls."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from austere.api import (
    ApprovalDecision,
    ApprovalRequest,
    AustereAPIError,
    Client,
    ClientConfig,
    QuestionRequest,
    QuestionResponse,
    RiskLevel,
    ToolSelection,
)
from austere.host import mapping, protocol
from austere.host.dispatch import Dispatcher, Outbound, RpcError, event_message

logger = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def client_config(config: dict[str, Any]) -> ClientConfig:
    """Build the SDK config; the user's ~/.austere/setting.json is never read."""
    values = dict(config)
    if not values["home"].strip():
        raise RpcError("configuration_error", "config.home must be a non-empty path")
    settings_file = values.pop("settings_file", None)
    if settings_file is not None and not Path(settings_file).expanduser().is_file():
        # load_settings() treats a missing file as "no settings"; a host that
        # named one expects its catalog, so fail loudly instead.
        raise RpcError("configuration_error", f"settings_file does not exist: {settings_file}")
    selection = values.pop("tool_selection", None)
    if selection is not None:
        allow_names, allow_risks = selection.get("allow_names"), selection.get("allow_risks")
        values["tool_selection"] = ToolSelection(
            allow_names=frozenset(allow_names) if allow_names is not None else None,
            deny_names=frozenset(selection.get("deny_names", ())),
            allow_risks=frozenset(RiskLevel(r) for r in allow_risks) if allow_risks is not None else None,
            deny_risks=frozenset(RiskLevel(r) for r in selection.get("deny_risks", ())),
        )
    for key in ("env_allow", "sandbox_writable", "skills_dirs", "retry_delays"):
        if key in values:
            values[key] = tuple(values[key])
    if isinstance(values.get("workspace"), list):
        values["workspace"] = tuple(values["workspace"])
    return ClientConfig(**values, read_settings=settings_file is not None, settings_file=settings_file)


class HostSession:
    """Protocol-level session state around a single ``Client``.

    Idle-only commands share one slot: a running turn or another idle-only
    command makes them answer ``busy`` rather than queue.
    """

    def __init__(self, outbound: Outbound) -> None:
        self._outbound = outbound
        self.session_id: str | None = None
        self._client: Client | None = None
        self._opening = False
        self._slot: str | None = None
        self._slot_free = asyncio.Event()
        self._slot_free.set()
        self._closing = False
        self._dirty = False
        self._auto_wake = True
        self._wake_suspended = False
        self._shutdown_task: asyncio.Task[dict[str, Any]] | None = None
        self.finished = asyncio.Event()
        self.exit_code = 0

    # --- registration and guards ------------------------------------------

    def register(self, dispatcher: Dispatcher) -> None:
        handlers: dict[str, Handler] = {
            "session.open": self._open,
            "session.close": self._close,
            "session.get_state": self._get_state,
        }
        for method, handler in handlers.items():
            dispatcher.register(method, self._guarded(method, handler))

    def _guarded(self, method: str, handler: Handler) -> Handler:
        idle_only = not protocol.METHODS[method].during_turn and method != "session.open"

        async def run(params: dict[str, Any]) -> dict[str, Any]:
            if method == "session.open":
                if self._closing:
                    raise RpcError("session_closing", "the host is shutting down")
                if self._client is not None:
                    raise RpcError("session_already_open", f"session {self.session_id} is already open")
                if self._opening:
                    raise RpcError("busy", "session.open is already in progress")
                return await handler(params)
            if self._client is None:
                raise RpcError("session_not_open", "call session.open first")
            if params["session_id"] != self.session_id:
                raise RpcError("session_mismatch", f"this host serves session {self.session_id}")
            if self._closing and method not in {"session.get_state", "session.close"}:
                raise RpcError("session_closing", "the session is closing")
            if not idle_only:
                return await handler(params)
            self._claim(method)
            try:
                return await handler(params)
            finally:
                if self._slot == method:
                    self._release()

        return run

    def _claim(self, owner: str) -> None:
        if self._slot is not None:
            raise RpcError("busy", f"the session is busy ({self._slot})", busy_with=self._slot)
        self._slot = owner
        self._slot_free.clear()

    def _release(self) -> None:
        self._slot = None
        self._slot_free.set()

    @property
    def client(self) -> Client:
        assert self._client is not None
        return self._client

    # --- session commands ---------------------------------------------------

    async def _open(self, params: dict[str, Any]) -> dict[str, Any]:
        version = params.get("protocol_version")
        if version is not None and version != protocol.PROTOCOL_VERSION:
            raise RpcError(
                "unsupported_protocol_version",
                f"this host speaks protocol version {protocol.PROTOCOL_VERSION}",
                supported=[protocol.PROTOCOL_VERSION],
            )
        config = client_config(params["config"])
        client = Client(config, on_approval=self._on_approval, on_question=self._on_question)
        self._opening = True
        try:
            try:
                await client.start()
            except ValueError as exc:
                raise RpcError("configuration_error", str(exc)) from exc
            info = await client.load_run(params["run_id"]) if "run_id" in params else None
            recovery = client.rollback_recovery()
        except BaseException:
            try:
                await client.close()
            except Exception:
                logger.debug("cleanup after a failed session.open also failed", exc_info=True)
            raise
        finally:
            self._opening = False
        self._client = client
        self.session_id = params["session_id"]
        self._auto_wake = params.get("auto_wake", True)
        return {
            "state": self._state(),
            "session": mapping.session_info(info) if info is not None else None,
            "recovery": mapping.recovery_info(recovery),
        }

    async def _get_state(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._state()

    def _state(self) -> dict[str, Any]:
        assert self.session_id is not None
        return mapping.session_state(
            self.session_id,
            self.client.status(),
            interaction_kind=None,
            interaction_id=None,
            auto_wake=self._auto_wake,
            auto_wake_suspended=self._wake_suspended,
        )

    async def _close(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self.shutdown()

    # --- interactions -------------------------------------------------------

    async def _on_approval(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision("cancel")

    async def _on_question(self, request: QuestionRequest) -> QuestionResponse:
        return QuestionResponse(canceled=True)

    # --- lifecycle ----------------------------------------------------------

    def emit(self, method: str, params: dict[str, Any]) -> None:
        self._outbound.send(event_message(method, params))

    def emit_error(self, reason: str, message: str, *, turn_id: str | None = None) -> None:
        self.emit(
            "session.error",
            {"session_id": self.session_id or "", "reason": reason, "message": message, "turn_id": turn_id},
        )

    def on_backpressure(self) -> None:
        logger.warning("protocol output backlog exceeded; stopping the current turn")
        if self._client is not None and self._client.request_stop("Host output backpressure"):
            self.emit_error("output_backpressure", "the frontend is not reading output; the current turn was stopped")

    def on_drained(self) -> None:
        logger.info("protocol output backlog drained")

    def on_input_closed(self) -> None:
        logger.info("stdin closed; shutting down")
        self._start_shutdown()

    def on_transport_lost(self) -> None:
        logger.warning("protocol output lost; shutting down")
        self._start_shutdown()

    def _start_shutdown(self) -> None:
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.get_running_loop().create_task(self._shutdown())

    async def shutdown(self) -> dict[str, Any]:
        """Stop, save and close once; every caller gets the same outcome."""
        self._start_shutdown()
        assert self._shutdown_task is not None
        return await asyncio.shield(self._shutdown_task)

    async def _shutdown(self) -> dict[str, Any]:
        self._closing = True
        result: dict[str, Any] = {"saved": True, "save_error": None, "close_error": None}
        failed = False
        try:
            client = self._client
            if client is None:
                return result
            client.request_stop("Host session closing")
            await self._slot_free.wait()
            saved, save_error, save_failed = await self._final_save(client)
            result.update(saved=saved, save_error=save_error)
            failed = save_failed
            try:
                await client.close()
            except Exception as exc:
                logger.exception("closing the SDK client failed")
                result["close_error"] = f"{type(exc).__name__}: {exc}"
                failed = True
            return result
        finally:
            self.exit_code = 1 if failed else 0
            logger.info("session closed: %s", result)
            self.finished.set()

    async def _final_save(self, client: Client) -> tuple[bool, str | None, bool]:
        """(saved, error, failed); skipping for a pending rollback is not a failure."""
        if not self._dirty:
            return True, None, False
        if client.status().state == "recovery_required":
            return False, "rollback recovery is pending; its recovery record keeps the saved state", False
        try:
            await client.save_run()
        except AustereAPIError as exc:
            return False, str(exc), True
        self._dirty = False
        return True, None, False
