"""LM Studio as a LangChain chat model, through its Responses API.

Why the Responses API: on `/v1/chat/completions` LM Studio reports no
cache use at all, so every turn looked like a cache miss even when its
prompt cache served the whole prefix. `/v1/responses` reports it
(`input_tokens_details.cached_tokens`). Measured on the same machine and
model, both endpoints share one cache and stream at the same speed.

The one gap: LM Studio streams the model's thinking as
`response.reasoning_text.delta` -- the open-weight form of the event --
and langchain-openai (1.6 through 1.8) only reads OpenAI's summary form,
`response.reasoning_summary_text.delta`, so the thinking was dropped. The
model stays a plain `ChatOpenAI`; only the HTTP transport underneath it
renames those events (and, for a non-streamed reply, moves the reasoning
text into the summary) so LangChain's own parser picks them up. Nothing
else in a request or reply is touched.
"""

from __future__ import annotations

import functools
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
from langchain_openai import ChatOpenAI

# The OpenAI client's own default; a long prefill on a laptop GPU can take minutes.
_TIMEOUT = httpx.Timeout(600.0, connect=10.0)

_RENAMES = {
    "response.reasoning_text.delta": "response.reasoning_summary_text.delta",
    "response.reasoning_text.done": "response.reasoning_summary_text.done",
}


def _as_summary(item: dict) -> dict:
    """A reasoning output item with its text moved into `summary`."""
    if item.get("type") != "reasoning" or item.get("summary"):
        return item
    texts = [part.get("text", "") for part in item.get("content") or [] if part.get("type") == "reasoning_text"]
    if not texts:
        return item
    return {**item, "summary": [{"type": "summary_text", "text": "".join(texts)}], "content": []}


def rewrite_event(event: dict) -> dict:
    """One Responses event, in the form langchain-openai reads."""
    kind = event.get("type")
    if kind in _RENAMES:
        event = {k: v for k, v in event.items() if k != "content_index"}
        return {**event, "type": _RENAMES[kind], "summary_index": 0}
    return event


def rewrite_line(line: bytes) -> bytes:
    """One server-sent-event line, rewritten when it names a thinking event."""
    if line.startswith(b"event:"):
        name = line[len(b"event:") :].strip().decode()
        return f"event: {_RENAMES[name]}".encode() if name in _RENAMES else line
    if not line.startswith(b"data:"):
        return line
    try:
        event = json.loads(line[len(b"data:") :])
    except ValueError:  # "[DONE]" and anything else that isn't an event
        return line
    if not isinstance(event, dict) or event.get("type") not in _RENAMES:
        return line
    return b"data: " + json.dumps(rewrite_event(event)).encode()


def _rewrite_body(body: bytes) -> bytes:
    """A whole (non-streamed) response, with its reasoning in `summary`."""
    try:
        data = json.loads(body)
    except ValueError:
        return body
    if not isinstance(data, dict) or not isinstance(data.get("output"), list):
        return body
    return json.dumps({**data, "output": [_as_summary(item) for item in data["output"]]}).encode()


def _lines(chunks: Iterator[bytes]) -> Iterator[bytes]:
    """Re-splits a byte stream on newlines; an event can span two reads."""
    pending = b""
    for chunk in chunks:
        pending += chunk
        *whole, pending = pending.split(b"\n")
        for line in whole:
            yield rewrite_line(line) + b"\n"
    if pending:
        yield rewrite_line(pending)


async def _alines(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    pending = b""
    async for chunk in chunks:
        pending += chunk
        *whole, pending = pending.split(b"\n")
        for line in whole:
            yield rewrite_line(line) + b"\n"
    if pending:
        yield rewrite_line(pending)


class _Stream(httpx.SyncByteStream):
    def __init__(self, response: httpx.Response) -> None:
        self.response = response

    def __iter__(self) -> Iterator[bytes]:
        yield from _lines(self.response.iter_raw())

    def close(self) -> None:
        self.response.close()


class _AsyncStream(httpx.AsyncByteStream):
    def __init__(self, response: httpx.Response) -> None:
        self.response = response

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for line in _alines(self.response.aiter_raw()):
            yield line

    async def aclose(self) -> None:
        await self.response.aclose()


def _is_stream(response: httpx.Response) -> bool:
    return response.headers.get("content-type", "").startswith("text/event-stream")


def _headers(response: httpx.Response) -> list[tuple[str, str]]:
    # The body changes length, so its old length (and encoding) can't stay.
    drop = {"content-length", "content-encoding", "transfer-encoding"}
    return [(k, v) for k, v in response.headers.items() if k.lower() not in drop]


class ReasoningTransport(httpx.BaseTransport, httpx.AsyncBaseTransport):
    """Wraps a transport, rewriting LM Studio's thinking events on the way in."""

    def __init__(self, inner: Any | None = None) -> None:
        # Made once: a transport is a connection pool.
        self.sync_inner = inner or httpx.HTTPTransport()
        self.async_inner = inner or httpx.AsyncHTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self.sync_inner.handle_request(request)
        if _is_stream(response):
            return httpx.Response(response.status_code, headers=_headers(response), stream=_Stream(response), request=request)
        body = response.read()
        response.close()
        return httpx.Response(response.status_code, headers=_headers(response), content=_rewrite_body(body), request=request)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self.async_inner.handle_async_request(request)
        if _is_stream(response):
            return httpx.Response(response.status_code, headers=_headers(response), stream=_AsyncStream(response), request=request)
        body = await response.aread()
        await response.aclose()
        return httpx.Response(response.status_code, headers=_headers(response), content=_rewrite_body(body), request=request)


@functools.cache
def _shared_clients() -> tuple[httpx.Client, httpx.AsyncClient]:
    """One pair of clients for every model: a model is built per turn, and
    a fresh connection pool each time would never be closed."""
    wrapped = ReasoningTransport()
    return httpx.Client(transport=wrapped, timeout=_TIMEOUT), httpx.AsyncClient(transport=wrapped, timeout=_TIMEOUT)


def chat_model(
    name: str, *, base_url: str, api_key: str | None = None, transport: Any | None = None, **kwargs: Any
) -> ChatOpenAI:
    """A ChatOpenAI for LM Studio's Responses API that keeps the thinking.

    Args:
        name: The model id as LM Studio lists it.
        base_url: LM Studio's OpenAI-compatible base, e.g. http://localhost:1234/v1.
        transport: The transport to wrap; tests pass a recorded one.
        **kwargs: Passed to ChatOpenAI (reasoning_effort, temperature, ...).
    """
    if transport is None:
        client, async_client = _shared_clients()
    else:
        wrapped = ReasoningTransport(transport)
        client, async_client = httpx.Client(transport=wrapped, timeout=_TIMEOUT), httpx.AsyncClient(transport=wrapped, timeout=_TIMEOUT)
    return ChatOpenAI(
        model=name,
        base_url=base_url,
        # LM Studio ignores the key unless its server requires one.
        api_key=api_key or "not-needed",
        use_responses_api=True,
        # LM Studio would otherwise keep every response in memory for
        # `previous_response_id`, which pos never uses: it sends the thread.
        store=False,
        http_client=client,
        http_async_client=async_client,
        **kwargs,
    )
