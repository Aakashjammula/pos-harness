"""LM Studio runs through the Responses API, which reports cached tokens.

Chat Completions on LM Studio reports no cache use at all, so every turn
looked like a miss. `/v1/responses` reports `cached_tokens`, but streams
the model's thinking as `response.reasoning_text.delta`, an event
langchain-openai drops -- so the adapter renames it to the summary event
LangChain does read. These tests feed recorded LM Studio events through a
real ChatOpenAI and check what comes out.
"""

from __future__ import annotations

import asyncio
import json

import httpx

from pos import config, lmstudio

SSE = [
    {"type": "response.created", "response": {"id": "resp_1", "object": "response", "created_at": 1, "status": "in_progress", "model": "spark", "output": [], "tools": [], "parallel_tool_calls": True, "tool_choice": "auto"}},
    {"type": "response.output_item.added", "output_index": 0, "item": {"id": "rs_1", "type": "reasoning", "summary": [], "content": []}},
    {"type": "response.reasoning_text.delta", "item_id": "rs_1", "output_index": 0, "content_index": 0, "delta": "Think ", "sequence_number": 3},
    {"type": "response.reasoning_text.delta", "item_id": "rs_1", "output_index": 0, "content_index": 0, "delta": "hard.", "sequence_number": 4},
    {"type": "response.reasoning_text.done", "item_id": "rs_1", "output_index": 0, "content_index": 0, "text": "Think hard.", "sequence_number": 5},
    {"type": "response.output_item.done", "output_index": 0, "item": {"id": "rs_1", "type": "reasoning", "summary": [], "content": [{"type": "reasoning_text", "text": "Think hard."}]}},
    {"type": "response.output_item.added", "output_index": 1, "item": {"id": "msg_1", "type": "message", "role": "assistant", "status": "in_progress", "content": []}},
    {"type": "response.content_part.added", "item_id": "msg_1", "output_index": 1, "content_index": 0, "part": {"type": "output_text", "text": "", "annotations": []}},
    {"type": "response.output_text.delta", "item_id": "msg_1", "output_index": 1, "content_index": 0, "delta": "Hi!", "sequence_number": 8},
    {"type": "response.completed", "response": {"id": "resp_1", "object": "response", "created_at": 1, "status": "completed", "model": "spark", "output": [], "tools": [], "parallel_tool_calls": True, "tool_choice": "auto",
     "usage": {"input_tokens": 1872, "output_tokens": 16, "total_tokens": 1888, "input_tokens_details": {"cached_tokens": 1870}, "output_tokens_details": {"reasoning_tokens": 12}}}},
]


def _sse_body() -> bytes:
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in SSE)


class _Recorded(httpx.BaseTransport, httpx.AsyncBaseTransport):
    """Answers every request with the recorded stream, split mid-line."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def _response(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = _sse_body()
        # Odd-sized pieces: an event split across reads must still be seen whole.
        parts = [body[i : i + 37] for i in range(0, len(body), 37)]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Bytes(parts))

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self._response(request)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return self._response(request)


class _Bytes(httpx.SyncByteStream, httpx.AsyncByteStream):
    def __init__(self, parts: list[bytes]) -> None:
        self.parts = parts

    def __iter__(self):
        yield from self.parts

    async def __aiter__(self):
        for part in self.parts:
            yield part


def _model(transport):
    return lmstudio.chat_model("spark", base_url="http://lmstudio.test/v1", transport=transport)


def test_lmstudio_uses_the_responses_api():
    model = config.build_model("lmstudio:spark")
    assert model.use_responses_api is True
    assert str(model.openai_api_base).rstrip("/") == config.LMSTUDIO_BASE_URL.rstrip("/")


def test_thinking_and_cache_come_through_a_stream():
    recorded = _Recorded()
    full = None
    for chunk in _model(recorded).stream("hi"):
        full = chunk if full is None else full + chunk
    reasoning = "".join(b.get("reasoning", "") for b in full.content_blocks if b["type"] == "reasoning")
    assert reasoning == "Think hard."
    assert full.text == "Hi!"
    assert full.usage_metadata["input_token_details"]["cache_read"] == 1870
    assert recorded.requests[0].url.path.endswith("/responses")


def test_thinking_streams_as_reasoning_deltas_async():
    async def collect() -> list[str]:
        pieces = []
        async for chunk in _model(_Recorded()).astream("hi"):
            pieces += [b.get("reasoning", "") for b in chunk.content_blocks if b["type"] == "reasoning"]
        return pieces

    pieces = asyncio.run(collect())
    assert "".join(pieces) == "Think hard."
    # Live, not in one lump at the end.
    assert [p for p in pieces if p] == ["Think ", "hard."]


def test_non_streamed_reply_keeps_thinking():
    body = {
        "id": "resp_2", "object": "response", "created_at": 1, "status": "completed", "model": "spark",
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        "output": [
            {"id": "rs_2", "type": "reasoning", "summary": [], "content": [{"type": "reasoning_text", "text": "Hmm."}]},
            {"id": "msg_2", "type": "message", "role": "assistant", "status": "completed",
             "content": [{"type": "output_text", "text": "Yes.", "annotations": []}]},
        ],
        "usage": {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13, "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 1}},
    }

    class _Json(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=body)

    reply = _model(_Json()).invoke("hi")
    reasoning = "".join(b.get("reasoning", "") for b in reply.content_blocks if b["type"] == "reasoning")
    assert reasoning == "Hmm."
    assert reply.text == "Yes."


def test_other_events_pass_through_unchanged():
    line = b'data: {"type": "response.output_text.delta", "delta": "x"}'
    assert lmstudio.rewrite_line(line) == line
    assert lmstudio.rewrite_line(b"event: response.output_text.delta") == b"event: response.output_text.delta"
    assert lmstudio.rewrite_line(b"data: [DONE]") == b"data: [DONE]"


def test_turns_share_one_connection_pool():
    # A model is built for every turn; a new pool each time would leak sockets.
    a = config.build_model("lmstudio:spark")
    b = config.build_model("lmstudio:spark")
    assert a.http_client is b.http_client
    assert a.http_async_client is b.http_async_client


# Recorded from LM Studio (Dec 2026): a tool call's arguments come only in
# `...arguments.done`, with no `...arguments.delta` before it.
_TOOL_START = {"type": "response.output_item.added", "output_index": 0, "item": {"id": "fc_1", "type": "function_call", "status": "in_progress", "arguments": "", "call_id": "call_1", "name": "ls"}, "sequence_number": 1}
_TOOL_DONE = {"type": "response.function_call_arguments.done", "item_id": "fc_1", "output_index": 0, "arguments": '{"path":"/home"}', "sequence_number": 3}
_TOOL_END = [
    {"type": "response.output_item.done", "output_index": 0, "item": {"id": "fc_1", "type": "function_call", "status": "completed", "arguments": '{"path":"/home"}', "call_id": "call_1", "name": "ls"}, "sequence_number": 4},
    SSE[-1],
]


class _RecordedEvents(_Recorded):
    def __init__(self, events: list[dict]) -> None:
        super().__init__()
        self.events = events

    def _response(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in self.events)
        parts = [body[i : i + 23] for i in range(0, len(body), 23)]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Bytes(parts))


def _tool_calls(events: list[dict]) -> list[dict]:
    full = None
    for chunk in _model(_RecordedEvents(events)).stream("list /home"):
        full = chunk if full is None else full + chunk
    return full.tool_calls


def test_tool_arguments_sent_only_in_done_still_arrive():
    calls = _tool_calls([SSE[0], _TOOL_START, _TOOL_DONE, *_TOOL_END])
    assert [(c["name"], c["args"]) for c in calls] == [("ls", {"path": "/home"})]


def test_tool_arguments_streamed_as_deltas_are_not_doubled():
    deltas = [
        {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "output_index": 0, "delta": '{"path":', "sequence_number": 2},
        {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "output_index": 0, "delta": '"/home"}', "sequence_number": 2},
    ]
    calls = _tool_calls([SSE[0], _TOOL_START, *deltas, _TOOL_DONE, *_TOOL_END])
    assert [(c["name"], c["args"]) for c in calls] == [("ls", {"path": "/home"})]
