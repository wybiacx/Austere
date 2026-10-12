"""Host entry point: ``python -m austere.host`` / ``austere-host``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from contextlib import suppress
from importlib import metadata
from typing import Any

from austere.host import protocol
from austere.host.dispatch import Dispatcher, event_message
from austere.host.session import HostSession
from austere.host.transport import StdioTransport, isolate_stdout

logger = logging.getLogger(__name__)

# Requests still running after shutdown get this long to answer before cancellation.
SETTLE_SECONDS = 5.0


def host_version() -> str:
    try:
        return metadata.version("austere")
    except metadata.PackageNotFoundError:
        return "unknown"


def capabilities(methods: list[str]) -> dict[str, Any]:
    return {
        "methods": methods,
        "events": list(protocol.EVENTS),
        "interaction_kinds": list(protocol.INTERACTION_KINDS),
        "attachment_sources": list(protocol.ATTACHMENT_SOURCES),
        "features": {
            "auto_wake": "session.notify" in methods,
            "rollback_recovery": "recovery.retry" in methods,
        },
    }


async def serve(transport: StdioTransport) -> int:
    session = HostSession(transport)
    dispatcher = Dispatcher(transport)
    session.register(dispatcher)
    transport.on_backpressure = session.on_backpressure
    transport.on_drained = session.on_drained
    transport.on_lost = session.on_transport_lost
    writer = asyncio.create_task(transport.run_writer())
    ready = {
        "protocol_version": protocol.PROTOCOL_VERSION,
        "host_version": host_version(),
        "capabilities": capabilities(dispatcher.methods),
    }
    transport.send(event_message("host.ready", ready))

    def too_large() -> None:
        limit = protocol.MAX_MESSAGE_BYTES
        dispatcher.reject(None, "message_too_large", f"message exceeds {limit} bytes", limit=limit)

    transport.start_reader(dispatcher.submit, too_large, session.on_input_closed)
    await session.finished.wait()
    await dispatcher.settle(SETTLE_SECONDS)
    await transport.flush()
    writer.cancel()
    with suppress(asyncio.CancelledError):
        await writer
    return session.exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="austere-host",
        description="Serve one Austere session over stdio (JSON-RPC 2.0, one JSON message per line).",
    )
    parser.add_argument(
        "--log-level",
        default="WARNING",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="stderr log level (stdout carries protocol data only)",
    )
    args = parser.parse_args(argv)
    log_format = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    logging.basicConfig(stream=sys.stderr, level=args.log_level, format=log_format)
    out_fd = isolate_stdout()
    return asyncio.run(serve(StdioTransport(out_fd)))
