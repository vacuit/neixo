"""Lightweight aiohttp-backed OpenAI-compatible Chat Completions client."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import aiohttp

__all__ = [
    "APIConnectionError",
    "APIStatusError",
    "APITimeoutError",
    "AsyncOpenAI",
    "ChatCompletion",
    "ChatCompletionMessage",
    "ChatCompletionMessageToolCall",
    "Choice",
    "CompletionUsage",
    "FunctionCall",
    "OpenAIError",
    "RateLimitError",
]

_DEFAULT_BASE_URL = "https://api.openai.com/v1"
_DEFAULT_TIMEOUT = 60.0
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


# ── Exceptions ──────────────────────────────────────────────────


class OpenAIError(Exception):
    """Base error for lightweight OpenAI-compatible HTTP client."""


class APIConnectionError(OpenAIError):
    """Raised when a network or connection error occurs."""

    def __init__(self, message: str = "Connection error.", *, request: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.request = request


class APITimeoutError(APIConnectionError):
    """Raised when an API request times out."""

    def __init__(self, message: str = "Request timed out.", *, request: Any = None) -> None:
        super().__init__(message, request=request)


@dataclass
class _ErrorResponse:
    """Minimal HTTP response snapshot attached to APIStatusError."""

    status_code: int
    headers: dict[str, str]
    url: str
    text: str


class APIStatusError(OpenAIError):
    """Raised on non-2xx HTTP status or invalid completion payload."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        response: _ErrorResponse | None = None,
        body: Any = None,
    ) -> None:
        full_msg = f"Error code: {status_code} - {message}" if message else f"Error code: {status_code}"
        super().__init__(full_msg)
        self.message = full_msg
        self.status_code = status_code
        self.response = response
        self.body = body


class RateLimitError(APIStatusError):
    """Raised when the upstream API returns HTTP 429."""


# ── Response models ─────────────────────────────────────────────


@dataclass
class FunctionCall:
    name: str
    arguments: str

    def model_dump(self) -> dict[str, Any]:
        return {"name": self.name, "arguments": self.arguments}


@dataclass
class ChatCompletionMessageToolCall:
    id: str
    function: FunctionCall
    type: str = "function"

    def model_dump(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "function": self.function.model_dump(),
        }


@dataclass
class ChatCompletionMessage:
    role: str = "assistant"
    content: str | None = None
    tool_calls: list[ChatCompletionMessageToolCall] | None = None
    reasoning_content: str | None = None
    model_extra: dict[str, Any] = field(default_factory=dict)

    def model_dump(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "role": self.role,
            "content": self.content,
            "tool_calls": [tc.model_dump() for tc in self.tool_calls] if self.tool_calls is not None else None,
        }
        if self.reasoning_content is not None:
            data["reasoning_content"] = self.reasoning_content
        if self.model_extra:
            for k, v in self.model_extra.items():
                data.setdefault(k, v)
        return data


@dataclass
class Choice:
    index: int
    message: ChatCompletionMessage
    finish_reason: str | None = None

    def model_dump(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "message": self.message.model_dump(),
            "finish_reason": self.finish_reason,
        }


@dataclass
class CompletionUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def model_dump(self) -> dict[str, Any]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass
class ChatCompletion:
    id: str
    model: str
    choices: list[Choice]
    created: int = 0
    object: str = "chat.completion"
    usage: CompletionUsage | None = None

    def model_dump(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "object": self.object,
            "created": self.created,
            "model": self.model,
            "choices": [c.model_dump() for c in self.choices],
            "usage": self.usage.model_dump() if self.usage is not None else None,
        }


# ── Helpers ─────────────────────────────────────────────────────


def _coerce_timeout(timeout: float | int | aiohttp.ClientTimeout | None) -> aiohttp.ClientTimeout:
    if isinstance(timeout, aiohttp.ClientTimeout):
        return timeout
    if timeout is None:
        return aiohttp.ClientTimeout()
    return aiohttp.ClientTimeout(total=float(timeout))


def _extract_error_message(body: Any, fallback_text: str) -> str:
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("detail") or err.get("code")
            if msg:
                return str(msg)
        elif err:
            return str(err)
        for key in ("message", "detail", "msg"):
            val = body.get(key)
            if val:
                return str(val)
    text = (fallback_text or "").strip()
    return text[:400] if text else "request failed"


def _parse_completion(data: dict[str, Any], *, fallback_model: str) -> ChatCompletion:
    raw_choices = data.get("choices")
    choices: list[Choice] = []
    known_msg_keys = frozenset({"role", "content", "tool_calls", "reasoning_content"})

    for i, raw_choice in enumerate(raw_choices or []):
        if not isinstance(raw_choice, dict):
            continue
        raw_msg = raw_choice.get("message")
        if not isinstance(raw_msg, dict):
            raw_msg = {}

        raw_tcs = raw_msg.get("tool_calls")
        tool_calls: list[ChatCompletionMessageToolCall] | None = None
        if isinstance(raw_tcs, list):
            parsed_tcs: list[ChatCompletionMessageToolCall] = []
            for j, tc in enumerate(raw_tcs):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function")
                if not isinstance(fn, dict):
                    fn = {}
                args = fn.get("arguments", "")
                if not isinstance(args, str):
                    args = json.dumps(args)
                parsed_tcs.append(
                    ChatCompletionMessageToolCall(
                        id=str(tc.get("id") or f"call_{i}_{j}"),
                        type=str(tc.get("type") or "function"),
                        function=FunctionCall(
                            name=str(fn.get("name") or ""),
                            arguments=args,
                        ),
                    )
                )
            tool_calls = parsed_tcs

        reasoning = raw_msg.get("reasoning_content")
        extra = {k: v for k, v in raw_msg.items() if k not in known_msg_keys}
        if reasoning is None and isinstance(extra.get("reasoning"), str):
            reasoning = extra["reasoning"]

        msg = ChatCompletionMessage(
            role=str(raw_msg.get("role") or "assistant"),
            content=raw_msg.get("content"),
            tool_calls=tool_calls,
            reasoning_content=reasoning if isinstance(reasoning, str) else None,
            model_extra=extra,
        )
        choices.append(
            Choice(
                index=int(raw_choice.get("index", i)),
                message=msg,
                finish_reason=raw_choice.get("finish_reason"),
            )
        )

    raw_usage = data.get("usage")
    usage: CompletionUsage | None = None
    if isinstance(raw_usage, dict):
        usage = CompletionUsage(
            prompt_tokens=int(raw_usage.get("prompt_tokens") or 0),
            completion_tokens=int(raw_usage.get("completion_tokens") or 0),
            total_tokens=int(raw_usage.get("total_tokens") or 0),
        )

    return ChatCompletion(
        id=str(data.get("id") or ""),
        object=str(data.get("object") or "chat.completion"),
        created=int(data.get("created") or 0),
        model=str(data.get("model") or fallback_model),
        choices=choices,
        usage=usage,
    )


def _retry_delay(attempt: int, headers: Mapping[str, str] | None = None) -> float:
    if headers:
        raw_after = headers.get("Retry-After") or headers.get("retry-after")
        if raw_after:
            with contextlib.suppress(ValueError):
                return min(max(float(raw_after), 0.0), 5.0)
    return min(0.5 * (2**attempt), 4.0)


# ── Client ──────────────────────────────────────────────────────


class _CompletionsResource:
    def __init__(self, client: AsyncOpenAI) -> None:
        self._client = client

    async def create(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        stream: bool = False,
        timeout: float | int | aiohttp.ClientTimeout | None = None,
        extra_headers: Mapping[str, str] | None = None,
        extra_body: Mapping[str, Any] | None = None,
        **extra: Any,
    ) -> ChatCompletion:
        if stream:
            raise NotImplementedError("streaming is not supported by llm_http")

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature
        if top_p is not None:
            payload["top_p"] = top_p
        if tools is not None:
            payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        for k, v in extra.items():
            if v is not None:
                payload[k] = v
        if isinstance(extra_body, Mapping):
            payload.update(extra_body)

        data = await self._client._post_json(
            "/chat/completions",
            payload,
            timeout=timeout,
            extra_headers=extra_headers,
        )
        return _parse_completion(data, fallback_model=model)


class _ChatResource:
    def __init__(self, client: AsyncOpenAI) -> None:
        self.completions = _CompletionsResource(client)


class AsyncOpenAI:
    """Drop-in async subset of openai.AsyncOpenAI backed by aiohttp."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | int | aiohttp.ClientTimeout | None = _DEFAULT_TIMEOUT,
        max_retries: int = 0,
        default_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.api_key = api_key or ""
        self.base_url = (base_url or _DEFAULT_BASE_URL).rstrip("/")
        self.timeout = _coerce_timeout(timeout)
        self.max_retries = max(0, int(max_retries))
        self.default_headers: dict[str, str] = dict(default_headers) if default_headers else {}
        self._session: aiohttp.ClientSession | None = None
        self._session_loop: asyncio.AbstractEventLoop | None = None
        self.chat = _ChatResource(self)

    def _build_headers(self, extra_headers: Mapping[str, str] | None = None) -> dict[str, str]:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        for k, v in self.default_headers.items():
            headers[str(k)] = str(v)
        if extra_headers:
            for k, v in extra_headers.items():
                headers[str(k)] = str(v)
        return headers

    def _ensure_session(self) -> aiohttp.ClientSession:
        loop = asyncio.get_running_loop()
        if self._session is None or self._session.closed or self._session_loop is not loop:
            self._session = aiohttp.ClientSession(
                timeout=self.timeout,
                connector=aiohttp.TCPConnector(limit=16),
            )
            self._session_loop = loop
        return self._session

    async def _post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout: float | int | aiohttp.ClientTimeout | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path if path.startswith('/') else '/' + path}"
        headers = self._build_headers(extra_headers)
        req_timeout = _coerce_timeout(timeout) if timeout is not None else self.timeout
        attempts = self.max_retries + 1

        for attempt in range(attempts):
            session = self._ensure_session()
            try:
                async with session.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=req_timeout,
                ) as resp:
                    raw_text = await resp.text()
                    resp_snapshot = _ErrorResponse(
                        status_code=resp.status,
                        headers=dict(resp.headers),
                        url=str(resp.url),
                        text=raw_text[:2000],
                    )
                    try:
                        parsed_body: Any = json.loads(raw_text) if raw_text else None
                    except ValueError:
                        parsed_body = None

                    if resp.status >= 400:
                        msg = _extract_error_message(parsed_body, raw_text)
                        err_cls = RateLimitError if resp.status == 429 else APIStatusError
                        err = err_cls(
                            msg,
                            status_code=resp.status,
                            response=resp_snapshot,
                            body=parsed_body if parsed_body is not None else raw_text[:2000],
                        )
                        if attempt < self.max_retries and resp.status in _RETRYABLE_STATUS_CODES:
                            await asyncio.sleep(_retry_delay(attempt, resp.headers))
                            continue
                        raise err

                    if not isinstance(parsed_body, dict) or not isinstance(parsed_body.get("choices"), list):
                        if isinstance(parsed_body, dict) and parsed_body.get("error"):
                            msg = _extract_error_message(parsed_body, raw_text)
                        else:
                            snippet = raw_text[:240].strip()
                            msg = f"non-completion payload: {snippet}" if snippet else "empty completion payload"
                        raise APIStatusError(
                            msg,
                            status_code=resp.status,
                            response=resp_snapshot,
                            body=parsed_body if parsed_body is not None else raw_text[:2000],
                        )

                    return parsed_body
            except (TimeoutError, aiohttp.ServerTimeoutError) as e:
                if attempt < self.max_retries:
                    await asyncio.sleep(_retry_delay(attempt))
                    continue
                total = req_timeout.total
                raise APITimeoutError(
                    f"Request timed out after {total}s" if total is not None else "Request timed out."
                ) from e
            except aiohttp.ClientError as e:
                if attempt < self.max_retries:
                    await asyncio.sleep(_retry_delay(attempt))
                    continue
                raise APIConnectionError(f"Connection error: {e}") from e

        raise APIConnectionError("Request failed after retries.")

    async def close(self) -> None:
        session = self._session
        session_loop = self._session_loop
        self._session = None
        self._session_loop = None
        if session is not None and not session.closed:
            try:
                cur_loop = asyncio.get_running_loop()
            except RuntimeError:
                cur_loop = None
            if cur_loop is not None and session_loop is cur_loop:
                with contextlib.suppress(Exception):
                    await session.close()

    async def __aenter__(self) -> AsyncOpenAI:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()
