"""Model adapters: a scripted one for tests and a real OpenAI-compatible one."""

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx

from skynet.budget import ProviderError


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: str  # raw JSON text, validated before anything runs
    # Opaque provider data that must be sent back with the call, such as
    # Gemini's thought signature. Never read, logged or trusted here.
    extra_content: dict | None = None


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
        reasoning_effort: str | None = None,  # only some models accept it
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._sleep = sleep
        self._allowance: tuple[float, float, float] | None = None
        self.name = model
        self.reasoning_effort = reasoning_effort
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._transport = transport

    def _remember(self, headers: httpx.Headers) -> None:
        try:
            self._allowance = (
                float(headers["x-ratelimit-remaining-tokens"]),
                float(headers["x-ratelimit-limit-tokens"]),
                time.monotonic(),
            )
        except (KeyError, ValueError):
            self._allowance = None  # this provider does not say

    def _pace(self, payload: dict, timeout: float) -> float:
        """Wait for the per-minute token allowance instead of drawing a 429.

        A refused request would use up one of the run's limited model calls.
        """
        if self._allowance is None:
            return 0.0
        remaining, per_minute, seen = self._allowance
        if per_minute <= 0:
            return 0.0
        refill = per_minute / 60
        available = min(per_minute, remaining + (time.monotonic() - seen) * refill)
        needed = min(per_minute, len(json.dumps(payload)) / 4 + REPLY_TOKENS)
        wait = min(max(0.0, (needed - available) / refill), max(0.0, timeout - 5))
        if wait:
            self._sleep(wait)
        return wait

    def complete(self, messages, tools, timeout) -> ModelReply:
        payload: dict[str, Any] = {"model": self.name, "messages": messages}
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        if tools:  # providers commonly reject an empty list
            payload["tools"] = tools
        waited = self._pace(payload, timeout)
        # One slow request must not consume the whole run: cap it so a retry fits.
        timeout = max(1.0, min(timeout - waited, ATTEMPT_SECONDS))
        try:
            with httpx.Client(transport=self._transport, timeout=timeout) as client:
                response = client.post(self._url, json=payload, headers=self._headers)
        except httpx.TimeoutException as error:
            raise ProviderError("timeout") from error
        except httpx.HTTPError as error:
            raise ProviderError("http") from error

        self._remember(response.headers)
        if response.status_code != 200:
            # The body is deliberately dropped: it may echo prompts or keys.
            # Only a short identifier-like error code is kept for diagnosis.
            raise ProviderError(
                "http",
                response.status_code,
                _seconds(response.headers),
                _error_code(response),
            )
        try:
            body = response.json()
            message = body["choices"][0]["message"]
            calls = tuple(
                ToolCall(
                    call_id=item["id"],
                    name=item["function"]["name"],
                    arguments=item["function"]["arguments"] or "{}",
                    extra_content=item.get("extra_content"),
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


ATTEMPT_SECONDS = 40.0

# Rough size of one request: four characters per token plus room for the reply.
REPLY_TOKENS = 900


def _error_code(response: httpx.Response) -> str | None:
    try:
        code = response.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return None
    return code if isinstance(code, str) and _CODE.fullmatch(code) else None


_CODE = re.compile(r"[a-z_]{1,60}")


def _seconds(headers: httpx.Headers) -> float | None:
    try:
        return max(0.0, float(headers["retry-after"]))
    except (KeyError, ValueError):
        return None


def load_env_file(path: Path) -> None:
    """Read SKYNET_* lines from a local .env. Real variables take priority."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.strip().partition("=")
        value = value.strip().strip("\"'")
        if separator and name.startswith("SKYNET_") and value:
            os.environ.setdefault(name, value)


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
        reasoning_effort=os.environ.get("SKYNET_MODEL_REASONING_EFFORT"),
    )
