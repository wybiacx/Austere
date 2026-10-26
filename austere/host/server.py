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
from austere.host.transport import HARD_LIMIT_BYTES, SOFT_LIMIT_BYTES, TAIL_BYTES, StdioTransport, isolate_stdout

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
            "host_tools": "session.open" in methods,
        },
    }


async def serve(transport: StdioTransport) -> int:
    session = HostSession(transport)
    dispatcher = Dispatcher(transport)
    session.register(dispatcher)
    transport.on_resync_required = session.on_resync_required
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
    parser.add_argument(
        "--output-soft-limit-kib",
        type=int,
        default=SOFT_LIMIT_BYTES // 1024,
        help="unread output backlog at which live output is trimmed to its tail",
    )
    parser.add_argument(
        "--output-hard-limit-kib",
        type=int,
        default=HARD_LIMIT_BYTES // 1024,
        help="unread output backlog at which live progress is dropped until the frontend resyncs",
    )
    parser.add_argument(
        "--output-tail-kib",
        type=int,
        default=TAIL_BYTES // 1024,
        help="text each backlogged live output stream keeps while trimming",
    )
    args = parser.parse_args(argv)
    if not 0 < args.output_tail_kib < args.output_soft_limit_kib < args.output_hard_limit_kib:
        parser.error(
            "output limits must satisfy 0 < --output-tail-kib < --output-soft-limit-kib < --output-hard-limit-kib"
        )
    log_format = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    logging.basicConfig(stream=sys.stderr, level=args.log_level, format=log_format)
    out_fd = isolate_stdout()
    transport = StdioTransport(
        out_fd,
        soft_limit=args.output_soft_limit_kib * 1024,
        hard_limit=args.output_hard_limit_kib * 1024,
        tail_bytes=args.output_tail_kib * 1024,
    )
    return asyncio.run(serve(transport))
