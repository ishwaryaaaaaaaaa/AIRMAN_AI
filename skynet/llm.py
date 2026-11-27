"""Model adapters: a scripted one for tests and a real OpenAI-compatible one."""

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from skynet.budget import ProviderError


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: str  # raw JSON text, validated before anything runs


@dataclass(frozen=True)
class ModelReply:
    tool_calls: tuple[ToolCall, ...] = ()
    text: str = ""
    # None means unknown, which is not the same as zero.
    input_tokens: int | None = None
    output_tokens: int | None = None


class ModelAdapter(Protocol):
    name: str

    def complete(
        self, messages: list[dict], tools: list[dict], timeout: float
    ) -> ModelReply: ...


Step = ModelReply | ProviderError | Callable[[list[dict]], ModelReply]


class ScriptedModel:
    """Replays ordered replies and errors. Not evidence of model quality."""

    name = "scripted"

    def __init__(self, steps: list[Step]):
        self._steps = list(steps)
        self.seen: list[list[dict]] = []

    def complete(self, messages, tools, timeout) -> ModelReply:
        self.seen.append([dict(m) for m in messages])
        if not self._steps:
            return ModelReply(text="(script exhausted)")
        step = self._steps.pop(0)
        if isinstance(step, ProviderError):
            raise step
        return step(messages) if callable(step) else step


class OpenAICompatibleModel:
    """Chat Completions with tool calling.

    Works with any provider that speaks this protocol, including local servers.
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        transport: httpx.BaseTransport | None = None,
    ):
        self.name = model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._transport = transport

    def complete(self, messages, tools, timeout) -> ModelReply:
        payload: dict[str, Any] = {"model": self.name, "messages": messages}
        if tools:  # providers commonly reject an empty list
            payload["tools"] = tools
        try:
            with httpx.Client(transport=self._transport, timeout=timeout) as client:
                response = client.post(self._url, json=payload, headers=self._headers)
        except httpx.TimeoutException as error:
            raise ProviderError("timeout") from error
        except httpx.HTTPError as error:
            raise ProviderError("http") from error

        if response.status_code != 200:
            # The body is deliberately dropped: it may echo prompts or keys.
            raise ProviderError(
                "http", response.status_code, _seconds(response.headers)
            )
        try:
            body = response.json()
            message = body["choices"][0]["message"]
            calls = tuple(
                ToolCall(
                    call_id=item["id"],
                    name=item["function"]["name"],
                    arguments=item["function"]["arguments"] or "{}",
                )
                for item in message.get("tool_calls") or []
            )
            usage = body.get("usage") or {}
            return ModelReply(
                tool_calls=calls,
                text=message.get("content") or "",
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
            )
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise ProviderError("malformed", 200) from error


def _seconds(headers: httpx.Headers) -> float | None:
    try:
        return max(0.0, float(headers["retry-after"]))
    except (KeyError, ValueError):
        return None


def model_from_env() -> ModelAdapter | None:
    """Real model only when explicitly configured with SKYNET_* variables.

    It deliberately ignores OPENAI_API_KEY so no money is spent by accident.
    """
    model = os.environ.get("SKYNET_MODEL_NAME")
    api_key = os.environ.get("SKYNET_MODEL_API_KEY")
    if not model or not api_key:
        return None
    return OpenAICompatibleModel(
        base_url=os.environ.get("SKYNET_MODEL_BASE_URL", "https://api.openai.com/v1"),
        model=model,
        api_key=api_key,
    )
