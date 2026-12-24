"""Databricks LLM gateway client (OpenAI-compatible chat completions + tools)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from .config import Config
from .identity import AuthError


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass
class LlmResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


class LlmProvider(Protocol):
    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        user: str,
        app_name: str,
        databricks_token: str,
        request_id: str,
    ) -> LlmResponse: ...


def gateway_tags(app_name: str, user: str) -> str:
    """Value for Databricks-Ai-Gateway-Request-Tags."""
    return json.dumps({"app": app_name, "user": user})


class DatabricksLlmGateway:
    """Calls a Databricks Model Serving endpoint over its OpenAI-compatible API.

    The Databricks AI Gateway request tags header records the app name and user
    for billing/audit; the app intentionally keeps no local token/cost ledger.
    """

    def __init__(self, config: Config, transport: Callable[[urllib.request.Request], bytes] | None = None) -> None:
        self.config = config
        self._transport = transport or self._default_transport

    @staticmethod
    def _default_transport(request: urllib.request.Request) -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=180) as response:  # nosec - configured workspace URL
                return response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise AuthError(f"Databricks LLM gateway returned HTTP {exc.code}: {detail[:500]}") from exc
        except urllib.error.URLError as exc:
            raise AuthError(f"Databricks LLM gateway is unreachable: {exc.reason}") from exc

    def url(self) -> str:
        endpoint = self.config.llm_endpoint.strip()
        if endpoint.startswith(("http://", "https://")):
            return endpoint
        return f"{self.config.databricks_host}/serving-endpoints/{endpoint.strip('/')}/invocations"

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        user: str,
        app_name: str,
        databricks_token: str,
        request_id: str,
    ) -> LlmResponse:
        payload: dict[str, Any] = {
            "messages": messages,
            "max_tokens": self.config.llm_max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        request = urllib.request.Request(
            self.url(),
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {databricks_token}",
                "Databricks-Ai-Gateway-Request-Tags": gateway_tags(app_name, user),
                "X-Request-Id": request_id,
            },
        )
        raw = json.loads(self._transport(request).decode("utf-8"))
        choices = raw.get("choices") or []
        if not choices:
            raise RuntimeError("Databricks LLM gateway returned no choices")
        message = choices[0].get("message") or {}
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        calls: list[ToolCall] = []
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            calls.append(
                ToolCall(
                    id=str(call.get("id") or f"call_{len(calls)}"),
                    name=str(function.get("name") or ""),
                    arguments=str(function.get("arguments") or "{}"),
                )
            )
        return LlmResponse(content=str(content), tool_calls=calls, raw=raw)


class OpenAiCompatibleLlmProvider:
    """Generic OpenAI-compatible chat completions provider (OpenRouter/OpenAI/Ollama/vLLM)."""

    def __init__(self, config: Config, transport: Callable[[urllib.request.Request], bytes] | None = None) -> None:
        self.config = config
        self._transport = transport or self._default_transport

    @staticmethod
    def _default_transport(request: urllib.request.Request) -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=180) as response:  # nosec - configured endpoint URL
                return response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise AuthError(f"LLM endpoint returned HTTP {exc.code}: {detail[:500]}") from exc
        except urllib.error.URLError as exc:
            raise AuthError(f"LLM endpoint is unreachable: {exc.reason}") from exc

    def url(self) -> str:
        base = str(self.config.llm_base_url or "").rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        user: str,
        app_name: str,
        databricks_token: str = "",
        request_id: str,
    ) -> LlmResponse:
        payload: dict[str, Any] = {
            "model": self.config.llm_model,
            "messages": messages,
            "max_tokens": self.config.llm_max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.llm_api_key}",
            "X-Request-Id": request_id,
        }
        headers.update(self.config.llm_headers)
        request = urllib.request.Request(
            self.url(),
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        raw = json.loads(self._transport(request).decode("utf-8"))
        choices = raw.get("choices") or []
        if not choices:
            raise RuntimeError("LLM endpoint returned no choices")
        message = choices[0].get("message") or {}
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        calls: list[ToolCall] = []
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            calls.append(
                ToolCall(
                    id=str(call.get("id") or f"call_{len(calls)}"),
                    name=str(function.get("name") or ""),
                    arguments=str(function.get("arguments") or "{}"),
                )
            )
        return LlmResponse(content=str(content), tool_calls=calls, raw=raw)


def make_llm_provider(config: Config, transport: Callable[[urllib.request.Request], bytes] | None = None) -> LlmProvider:
    if config.llm_provider == "databricks":
        return DatabricksLlmGateway(config, transport=transport)
    if config.llm_provider == "openai_compatible":
        return OpenAiCompatibleLlmProvider(config, transport=transport)
    raise ValueError(f"unknown LLM provider {config.llm_provider!r}")


class ScriptedLlmProvider:
    """Deterministic provider for tests/local development."""

    def __init__(self, responses: list[LlmResponse] | None = None, handler: Callable[..., LlmResponse] | None = None) -> None:
        self.responses = list(responses or [])
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    def complete(self, messages, tools, *, user, app_name, databricks_token, request_id) -> LlmResponse:
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "user": user,
                "app_name": app_name,
                "databricks_token": databricks_token,
                "request_id": request_id,
            }
        )
        if self.handler is not None:
            return self.handler(messages=messages, tools=tools, user=user)
        if not self.responses:
            return LlmResponse(content="No scripted response.")
        return self.responses.pop(0)
