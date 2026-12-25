"""Provider contracts, offline mock, and Gemini Developer API support."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from pydantic import Field, JsonValue

from agentplan_aepm.ir import Artifact, Inference, canonical


class Usage(Artifact):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cost_usd: float = Field(ge=0)


class Response(Artifact):
    value: JsonValue
    usage: Usage


class Provider(Protocol):
    def count_input(self, config: Inference, payload: str) -> int: ...
    def generate(self, config: Inference, payload: str, input_tokens: int) -> Response: ...


@dataclass(frozen=True)
class Price:
    input_per_million: float
    output_per_million: float

    def usage(self, input_tokens: int, output_tokens: int) -> Usage:
        return Usage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=(
                input_tokens * self.input_per_million + output_tokens * self.output_per_million
            )
            / 1e6,
        )


class MockProvider:
    """The supplied decision function must be deterministic for reproducible tests."""

    def __init__(
        self, respond: Callable[[Inference, str], JsonValue], prices: Mapping[str, Price]
    ) -> None:
        self.respond = respond
        self.prices = prices

    def count_input(self, config: Inference, payload: str) -> int:
        return len((config.system_prompt + payload).encode())

    def generate(self, config: Inference, payload: str, input_tokens: int) -> Response:
        price = self.prices[config.model]
        value = self.respond(config, payload)
        usage = price.usage(input_tokens, len(canonical(value).encode()))
        return Response(value=value, usage=usage)


class GeminiProvider:
    """Gemini REST SDK integration. Prices are user-supplied estimates."""

    def __init__(self, prices: Mapping[str, Price], api_key: str | None = None) -> None:
        from google import genai
        from google.genai import types

        self._client = genai.Client(
            api_key=api_key,
            vertexai=False,
            http_options=types.HttpOptions(
                timeout=30000, retry_options=types.HttpRetryOptions(attempts=1)
            ),
        )
        self.prices = prices

    @staticmethod
    def _content(config: Inference, payload: str) -> str:
        # Count and generate use the exact same content in the Developer API.
        return config.system_prompt + "\n\nInput (JSON):\n" + payload

    def count_input(self, config: Inference, payload: str) -> int:
        if config.model not in self.prices:
            raise ValueError(f"missing price for model {config.model}")
        count = self._client.models.count_tokens(
            model=config.model, contents=self._content(config, payload)
        )
        if count.total_tokens is None:
            raise ValueError("Gemini did not report the input token count")
        return count.total_tokens

    def generate(self, config: Inference, payload: str, input_tokens: int) -> Response:
        from google.genai import types

        result = self._client.models.generate_content(
            model=config.model,
            contents=self._content(config, payload),
            config=types.GenerateContentConfig(
                temperature=config.temperature,
                max_output_tokens=config.max_output_tokens,
                response_mime_type="application/json",
            ),
        )
        metadata = result.usage_metadata
        if result.text is None or metadata is None or metadata.prompt_token_count is None:
            raise ValueError("Gemini did not return JSON text and token usage")
        if metadata.candidates_token_count is None:
            raise ValueError("Gemini did not report output token usage")
        output_tokens = metadata.candidates_token_count + (metadata.thoughts_token_count or 0)
        usage = self.prices[config.model].usage(metadata.prompt_token_count, output_tokens)
        import json

        return Response(value=json.loads(result.text), usage=usage)
