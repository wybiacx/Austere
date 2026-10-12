"""One host session: owns the Client and turns protocol requests into SDK calls."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from pathlib import Path
from typing import Any

from austere.api import (
    AttachmentSpec,
    AustereAPIError,
    AustereExecutionError,
    AustereStateError,
    Client,
    ClientConfig,
    HostContext,
    RiskLevel,
    SessionInfo,
    ToolSelection,
    TurnEvent,
    TurnFinished,
    TurnStarted,
    TurnStream,
)
from austere.host import mapping, protocol
from austere.host.dispatch import Dispatcher, Handler, Outbound, Reply, RpcError, event_message
from austere.host.interactions import InteractionBridge

logger = logging.getLogger(__name__)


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


def _attachment(item: dict[str, Any], index: int) -> AttachmentSpec:
    """Paths go to the SDK as-is (it reads and checks them inside the turn); inline data is decoded here."""
    if "path" in item:
        return AttachmentSpec(path=item["path"], kind=item.get("kind"), mime_type=item.get("mime_type"))
    where = f"params.attachments[{index}]"
    mime_type = item["mime_type"]
    if not mime_type.startswith("image/"):
        raise RpcError("invalid_params", f"{where}.mime_type: inline attachments must be images")
    try:
        data = base64.b64decode(item["data_base64"], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise RpcError("invalid_params", f"{where}.data_base64: not valid base64") from exc
    return AttachmentSpec(data=data, mime_type=mime_type, name=item.get("name"), kind="image")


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
        self._turn_task: asyncio.Task[None] | None = None
        self._closing = False
        self._dirty = False
        self._auto_wake = True
        self._wake_suspended = False
        self._backpressured = False
        # Set whenever something that may let a wake start changes (slot freed, suspension lifted, output drained).
        self._wake_check = asyncio.Event()
        self._wake_task: asyncio.Task[None] | None = None
        self._shutdown_task: asyncio.Task[dict[str, Any]] | None = None
        self._bridge = InteractionBridge(self.emit, lambda: self.session_id or "", self._current_turn_id)
        self.finished = asyncio.Event()
        self.exit_code = 0

    # --- registration and guards ------------------------------------------

    def register(self, dispatcher: Dispatcher) -> None:
        handlers: dict[str, Handler] = {
            "session.open": self._open,
            "session.close": self._close,
            "session.get_state": self._get_state,
            "session.history": self._history,
            "session.load_run": self._load_run,
            "session.new_run": self._new_run,
            "session.save_run": self._save_run,
            "turn.start": self._turn_start,
            "turn.resume": self._turn_resume,
            "turn.stop": self._turn_stop,
            "turn.steer": self._turn_steer,
            "session.notify": self._notify,
            "interaction.respond": self._respond,
            "task.list": self._task_list,
            "task.kill": self._task_kill,
            "plan.exit": self._plan_exit,
            "model.list": self._model_list,
            "model.reasoning_options": self._model_reasoning_options,
            "model.set": self._model_set,
            "recovery.get": self._recovery_get,
            "recovery.retry": self._recovery_retry,
            "recovery.abandon": self._recovery_abandon,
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
        self._wake_check.set()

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
        client = Client(config, on_approval=self._bridge.on_approval, on_question=self._bridge.on_question)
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
        if self._auto_wake:
            self._wake_task = asyncio.get_running_loop().create_task(self._wake_loop())
        return {
            "state": self._state(),
            "session": mapping.session_info(info) if info is not None else None,
            "recovery": mapping.recovery_info(recovery),
        }

    async def _get_state(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._state()

    def _state(self) -> dict[str, Any]:
        assert self.session_id is not None
        kind, interaction_id = self._bridge.current() or (None, None)
        return mapping.session_state(
            self.session_id,
            self.client.status(),
            interaction_kind=kind,
            interaction_id=interaction_id,
            auto_wake=self._auto_wake,
            auto_wake_suspended=self._wake_suspended,
        )

    async def _close(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self.shutdown()

    async def _history(self, params: dict[str, Any]) -> dict[str, Any]:
        return mapping.history(self.client.history())

    def _run_result(self, info: SessionInfo) -> dict[str, Any]:
        recovery = mapping.recovery_info(self.client.rollback_recovery())
        return {"session": mapping.session_info(info), "recovery": recovery}

    async def _load_run(self, params: dict[str, Any]) -> dict[str, Any]:
        info = await self.client.load_run(params["run_id"])
        self._dirty = False
        return self._run_result(info)

    async def _new_run(self, params: dict[str, Any]) -> dict[str, Any]:
        info = await self.client.new_run(discard_unsaved=params.get("discard_unsaved", False))
        self._dirty = False
        return self._run_result(info)

    async def _save_run(self, params: dict[str, Any]) -> dict[str, Any]:
        info = await self.client.save_run()
        self._dirty = False
        return self._run_result(info)

    # --- turns --------------------------------------------------------------

    async def _turn_start(self, params: dict[str, Any]) -> Reply:
        items = params.get("context", [])
        context = [HostContext(item["label"], item["content"], item.get("ref", "")) for item in items]
        attachments = [_attachment(item, index) for index, item in enumerate(params.get("attachments", []))]
        stream = self.client.stream(
            params["text"],
            plan=params.get("plan", False),
            context=context,
            attachments=attachments,
            timeout=params.get("timeout"),
        )
        return await self._begin_turn(stream)

    async def _turn_resume(self, params: dict[str, Any]) -> Reply:
        return await self._begin_turn(self.client.resume_stream(timeout=params.get("timeout")))

    async def _turn_stop(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"requested": self.client.request_stop("Host requested stop")}

    async def _begin_turn(self, stream: TurnStream, *, reply: bool = True) -> Reply:
        """Enter the stream and hand the slot to the pump; the caller already holds the slot.

        The pump is the stream's only consumer (the SDK binds it to one task).
        It passes turn_started back for the accepted reply and emits nothing
        until that reply is queued.
        """
        if self.client.status().state == "recovery_required":
            raise RpcError(
                "recovery_required", "resolve the pending rollback (recovery.retry or recovery.abandon) first"
            )
        await stream.__aenter__()
        self._slot = "turn"
        self._dirty = True
        loop = asyncio.get_running_loop()
        first: asyncio.Future[TurnStarted] = loop.create_future()
        gate = asyncio.Event()
        if not reply:
            gate.set()
        self._turn_task = loop.create_task(self._pump(stream, first, gate))
        try:
            started = await asyncio.shield(first)
        except BaseException:
            gate.set()
            raise
        return Reply({"turn_id": started.turn_id, "run_id": started.run_id, "trigger": started.trigger}, gate.set)

    async def _pump(self, stream: TurnStream, first: asyncio.Future[TurnStarted], gate: asyncio.Event) -> None:
        """Drain the SDK stream continuously; emitting never waits on the frontend."""
        turn_id: str | None = None
        trigger = ""
        try:
            try:
                async for event in stream:
                    if not first.done():
                        # turn_started is always the first stream event.
                        assert isinstance(event, TurnStarted)
                        turn_id, trigger = event.turn_id, event.trigger
                        first.set_result(event)
                        await gate.wait()
                    self._emit_turn_event(event)
                    if isinstance(event, TurnFinished):
                        self._note_outcome(trigger, event.result.status, event.turn_id)
            except AustereExecutionError:
                pass  # turn.finished already carried the error result
            except Exception as exc:
                logger.exception("turn %s event pump failed", turn_id)
                self.emit_error("internal_error", f"event pump failed: {type(exc).__name__}: {exc}", turn_id=turn_id)
                if not first.done():
                    first.set_exception(exc)
            finally:
                try:
                    await stream.__aexit__(None, None, None)
                except AustereExecutionError:
                    pass
                except Exception:
                    logger.exception("closing turn %s failed", turn_id)
        finally:
            if not first.done():
                first.set_exception(RuntimeError("the turn stream ended before turn_started"))
            self._turn_task = None
            self._release()

    def _emit_turn_event(self, event: TurnEvent) -> None:
        assert self.session_id is not None
        for method, params in mapping.turn_event(self.session_id, event):
            self.emit(method, params)

    def _note_outcome(self, trigger: str, status: str, turn_id: str) -> None:
        """A failed wake turn suspends auto wake so it cannot restart failing turns in a loop."""
        if trigger == "wake" and status == "error":
            if self._auto_wake and not self._wake_suspended:
                self._wake_suspended = True
                self.emit_error(
                    "auto_wake_suspended",
                    "a wake turn failed; auto wake resumes after session.notify or a turn that ends without error",
                    turn_id=turn_id,
                )
        elif status != "error" and self._wake_suspended:
            self._wake_suspended = False
            self._wake_check.set()

    # --- background tasks, plan and model -------------------------------------

    async def _task_list(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"tasks": [mapping.background_task(task) for task in self.client.background_tasks()]}

    async def _task_kill(self, params: dict[str, Any]) -> dict[str, Any]:
        return mapping.kill_result(await self.client.kill_background_task(params["kind"], params["task_id"]))

    async def _plan_exit(self, params: dict[str, Any]) -> dict[str, Any]:
        exited = await self.client.exit_plan_mode()
        if exited:
            self._dirty = True
        return {"exited": exited}

    async def _model_list(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"models": [mapping.model_info(model) for model in self.client.models()]}

    async def _model_reasoning_options(self, params: dict[str, Any]) -> dict[str, Any]:
        return mapping.reasoning_options(self.client.reasoning_options(params["provider"], params["model"]))

    async def _model_set(self, params: dict[str, Any]) -> dict[str, Any]:
        result = await self.client.set_model(params["provider"], params["model"], params.get("reasoning", "default"))
        return mapping.model_switch(result)

    # --- rollback recovery --------------------------------------------------

    async def _recovery_get(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"recovery": mapping.recovery_info(self.client.rollback_recovery())}

    async def _recovery_retry(self, params: dict[str, Any]) -> dict[str, Any]:
        recovery = await self.client.retry_rollback(force=params.get("force", False))
        return {"recovery": mapping.recovery_info(recovery)}

    async def _recovery_abandon(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"recovery": mapping.recovery_info(await self.client.abandon_rollback())}

    # --- steer, notify and wake ---------------------------------------------

    async def _turn_steer(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self.client.steer(params["text"])
        return {"status": result.status, "steer_id": result.steer_id}

    async def _notify(self, params: dict[str, Any]) -> dict[str, Any]:
        self.client.notify(params["source"], params["text"])
        if self._wake_suspended:
            self._wake_suspended = False
            self._wake_check.set()
        return {}

    def _can_auto_wake(self) -> bool:
        return not (self._closing or self._wake_suspended or self._backpressured or self._slot is not None)

    async def _wake_loop(self) -> None:
        """Pull wakes from the SDK and start wake turns; a frontend turn.start that loses the race gets busy."""
        client = self.client
        while not self._closing:
            try:
                await client.wait_for_wake()
            except AustereStateError:
                return  # the client closed
            if not self._can_auto_wake():
                self._wake_check.clear()
                if not self._can_auto_wake():
                    await self._wake_check.wait()
                continue
            self._claim("wake")
            try:
                await self._begin_turn(client.wake_stream(), reply=False)
            except (AustereAPIError, RpcError) as exc:
                # e.g. the notification was consumed by a turn that started first.
                logger.info("wake turn not started: %s", exc)
                await asyncio.sleep(0.05)
            finally:
                if self._slot == "wake":
                    self._release()

    # --- interactions -------------------------------------------------------

    def _current_turn_id(self) -> str | None:
        return self._client.status().turn_id if self._client is not None else None

    async def _respond(self, params: dict[str, Any]) -> dict[str, Any]:
        self._bridge.respond(params["interaction_id"], params["response"])
        return {}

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
        self._backpressured = True
        if self._client is not None and self._client.request_stop("Host output backpressure"):
            self.emit_error("output_backpressure", "the frontend is not reading output; the current turn was stopped")

    def on_drained(self) -> None:
        logger.info("protocol output backlog drained")
        self._backpressured = False
        self._wake_check.set()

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
        self._bridge.closing = True
        result: dict[str, Any] = {"saved": True, "save_error": None, "close_error": None}
        failed = False
        try:
            client = self._client
            if client is None:
                return result
            client.request_stop("Host session closing")
            if self._wake_task is not None:
                self._wake_task.cancel()
                await asyncio.gather(self._wake_task, return_exceptions=True)
            await self._slot_free.wait()
            if self._dirty:
                # A pending rollback cannot coexist with unsaved work here: loading
                # clears the flag and no turn can start before recovery is resolved.
                try:
                    await client.save_run()
                    self._dirty = False
                except AustereAPIError as exc:
                    result.update(saved=False, save_error=str(exc))
                    failed = True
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
