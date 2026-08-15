from __future__ import annotations

from typing import Any


class _CaptureClient:
    def __init__(self, *, stream_chunks: list[dict[str, Any]], response: dict[str, Any]):
        self.calls: list[dict[str, Any]] = []
        self.chat = _CaptureChat(self, stream_chunks=stream_chunks, response=response)


class _CaptureChat:
    def __init__(self, capture: _CaptureClient, *, stream_chunks: list[dict[str, Any]], response: dict[str, Any]):
        self.completions = _CaptureCompletions(capture, stream_chunks=stream_chunks, response=response)


class _CaptureCompletions:
    def __init__(self, capture: _CaptureClient, *, stream_chunks: list[dict[str, Any]], response: dict[str, Any]):
        self.capture = capture
        self.stream_chunks = stream_chunks
        self.response = response

    async def create(self, **kwargs):
        self.capture.calls.append(dict(kwargs))
        if kwargs.get("stream"):

            async def _stream():
                for chunk in self.stream_chunks:
                    yield _RawObject(chunk)

            return _stream()
        return _RawObject(self.response)


class _RawObject:
    def __init__(self, raw: dict[str, Any]):
        self.raw = raw

    def model_dump(self) -> dict[str, Any]:
        return self.raw
