"""Thinking models on local OpenAI-compatible servers keep their reasoning.

llama.cpp, vLLM and others return a model's thinking as `reasoning_content`
next to the answer. LangChain's ChatOpenAI drops that field both ways, so in
a tool loop the model never sees what it was thinking a step ago: each call
starts its reasoning over. Qwen's chat template is made for the other way
round -- the assistant turns since the user's last message carry their
reasoning, and older ones don't.

This client keeps `reasoning_content` from replies (whole and streamed) in
the message's `additional_kwargs`, and sends it back on the assistant turns
after the last user message. POS_SEND_REASONING=0 turns the sending off, for
a server that refuses the extra field.
"""

from __future__ import annotations

import os
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import ChatOpenAI

FIELD = "reasoning_content"


def _sending() -> str:
    return os.environ.get("POS_SEND_REASONING", "1").strip().lower()


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _reasoning_of(message: Any) -> str:
    value = _get(message, FIELD) or _get(message, "reasoning")
    if not value:
        extra = _get(message, "model_extra") or {}
        value = extra.get(FIELD) or extra.get("reasoning") if isinstance(extra, dict) else None
    return value if isinstance(value, str) else ""


class ReasoningChatOpenAI(ChatOpenAI):
    """ChatOpenAI for local servers, with the model's reasoning kept and sent back."""

    def _create_chat_result(self, response: Any, generation_info: dict | None = None) -> Any:
        result = super()._create_chat_result(response, generation_info)
        choices = _get(response, "choices") or []
        for gen, choice in zip(result.generations, choices):
            reasoning = _reasoning_of(_get(choice, "message"))
            if reasoning:
                gen.message.additional_kwargs[FIELD] = reasoning
        return result

    def _convert_chunk_to_generation_chunk(self, chunk: dict, default_chunk_class: type,
                                           base_generation_info: dict | None) -> Any:
        gen = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
        choices = chunk.get("choices") or chunk.get("chunk", {}).get("choices") or []
        if gen is not None and choices:
            reasoning = _reasoning_of(choices[0].get("delta") or {})
            if reasoning:
                gen.message.additional_kwargs[FIELD] = reasoning
        return gen

    def _get_request_payload(self, input_: Any, *, stop: list[str] | None = None, **kwargs: Any) -> dict:
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        sent = payload.get("messages")
        mode = _sending()
        if mode == "0" or not isinstance(sent, list):
            return payload
        messages = self._convert_input(input_).to_messages()
        if len(messages) != len(sent):
            return payload
        last_user = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=-1)
        if mode == "all":
            indices = list(range(last_user + 1, len(messages)))
        else:
            # Keep reasoning only on the most recent assistant step after the last user message:
            # avoids accumulating 3-10 stale <think> blocks in long tool loops on small local models.
            last_ai = max(
                (i for i in range(last_user + 1, len(messages)) if isinstance(messages[i], AIMessage)),
                default=-1,
            )
            indices = [last_ai] if last_ai >= 0 else []
        for i in indices:
            m = messages[i]
            reasoning = m.additional_kwargs.get(FIELD) if isinstance(m, AIMessage) else None
            if reasoning and isinstance(sent[i], dict) and sent[i].get("role") == "assistant":
                sent[i][FIELD] = reasoning
        return payload
