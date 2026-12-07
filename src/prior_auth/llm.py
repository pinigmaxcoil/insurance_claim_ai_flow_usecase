"""Provider-neutral LLM interface, prompt loading and the Gemini implementation."""

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from string import Template
from typing import Protocol

from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from prior_auth.config import Settings

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).parent / "prompts"


class LLMError(RuntimeError):
    """The model could not produce a usable answer."""


@dataclass(frozen=True)
class LLMUsage:
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int


@dataclass(frozen=True)
class LLMResponse[T: BaseModel]:
    parsed: T
    usage: LLMUsage


class LLMClient(Protocol):
    """What the pipeline needs from a language model, independent of the provider."""

    def generate_structured[T: BaseModel](
        self, *, system: str, prompt: str, schema: type[T]
    ) -> LLMResponse[T]: ...


def render_prompt(name: str, **values: str) -> str:
    """Fill a versioned prompt template. Uses $placeholders so JSON braces stay literal."""
    template = (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")
    return Template(template).substitute(values)


class GeminiClient:
    """LLMClient backed by the Gemini API.

    Transient HTTP failures (429, 5xx) are retried by the SDK with backoff. This class
    only retries when the model answers with JSON that does not match the schema.
    """

    def __init__(self, settings: Settings) -> None:
        self.model = settings.gemini_model
        self._max_attempts = settings.llm_max_attempts
        self._client = genai.Client(
            api_key=settings.gemini_api_key.get_secret_value(),
            http_options=types.HttpOptions(
                timeout=int(settings.llm_timeout_s * 1000),
                retry_options=types.HttpRetryOptions(attempts=settings.llm_max_attempts),
            ),
        )

    def generate_structured[T: BaseModel](
        self, *, system: str, prompt: str, schema: type[T]
    ) -> LLMResponse[T]:
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
        )

        for attempt in range(1, self._max_attempts + 1):
            started = time.perf_counter()
            try:
                response = self._client.models.generate_content(
                    model=self.model, contents=prompt, config=config
                )
            except errors.APIError as error:
                raise LLMError(f"Gemini request failed: {error}") from error

            usage = self._usage(response, started)
            try:
                parsed = schema.model_validate_json(response.text or "")
            except ValidationError as error:
                # Log only where it failed: the error text would copy patient data into the log
                fields = [".".join(map(str, e["loc"])) for e in error.errors()]
                logger.warning("Attempt %d: response did not match schema at %s", attempt, fields)
                continue

            logger.info(
                "Gemini %s: %d in / %d out tokens, %d ms",
                usage.model,
                usage.input_tokens,
                usage.output_tokens,
                usage.latency_ms,
            )
            return LLMResponse(parsed=parsed, usage=usage)

        raise LLMError(f"No valid {schema.__name__} after {self._max_attempts} attempts")

    def _usage(self, response: types.GenerateContentResponse, started: float) -> LLMUsage:
        metadata = response.usage_metadata
        return LLMUsage(
            model=self.model,
            input_tokens=(metadata.prompt_token_count or 0) if metadata else 0,
            output_tokens=(metadata.candidates_token_count or 0) if metadata else 0,
            latency_ms=round((time.perf_counter() - started) * 1000),
        )
