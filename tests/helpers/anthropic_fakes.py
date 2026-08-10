from __future__ import annotations


class _FakeAnthropicClient:
    def __init__(self, raw_events=None, raw_response=None):
        self.messages = _FakeAnthropicMessages(raw_events or [], raw_response)
        self.closed = False

    async def close(self):
        self.closed = True


class _FakeAnthropicMessages:
    def __init__(self, raw_events, raw_response):
        self.raw_events = raw_events
        self.raw_response = raw_response or {"content": [], "usage": {}}
        self.requests = []

    async def create(self, **payload):
        self.requests.append(payload)
        if payload.get("stream"):
            return _FakeAnthropicStream(self.raw_events)
        return _FakeAnthropicObject(self.raw_response)


class _FakeAnthropicStream:
    def __init__(self, raw_events):
        self.raw_events = raw_events

    async def __aiter__(self):
        for event in self.raw_events:
            if isinstance(event, Exception):
                raise event
            yield _FakeAnthropicObject(event)


class _FakeAnthropicObject:
    def __init__(self, raw):
        self.raw = raw

    def to_dict(self):
        return dict(self.raw)
