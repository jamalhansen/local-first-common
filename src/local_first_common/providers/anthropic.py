import base64
import logging
import os
from typing import Any, ClassVar

from .base import BaseProvider

# claude-sonnet-5 and later think before answering, and the hidden reasoning counts against
# max_tokens. At 4096, a long structured reply (the curator's 5-work exhibition) was cut off
# mid-string and failed JSON parsing (2026-10-31, curator-agent's first scheduled run).
_MAX_OUTPUT_TOKENS = 16000

logger = logging.getLogger(__name__)

try:
    from anthropic import Anthropic as _Anthropic  # pyright: ignore[reportMissingImports]  # optional extra
    from anthropic import AsyncAnthropic as _AsyncAnthropic  # pyright: ignore[reportMissingImports]  # optional extra
except ImportError:
    _Anthropic = None  # type: ignore[assignment,misc]
    _AsyncAnthropic = None  # type: ignore[assignment,misc]


def _detect_image_media_type(img_b64: str) -> str:
    """Sniff an image's real media type from its (base64-encoded) magic bytes.

    Claude's vision API rejects a mismatched declared media type, so guessing
    wrong for anything but a JPEG silently breaks vision calls. Falls back to
    JPEG (the previous hardcoded assumption) for anything unrecognized, rather
    than failing a call outright over a format this doesn't know.
    """
    try:
        raw = base64.b64decode(img_b64)
    except Exception:  # noqa: BLE001 - malformed input; fall through to the same default as an unrecognized format
        return "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _extract_text(message: Any) -> str:
    """Concatenate text from a message's content blocks.

    Some models (e.g. extended-thinking-capable ones) return a ThinkingBlock
    ahead of the TextBlock, so content[0] is not reliably the text block.
    """
    return "".join(block.text for block in message.content if hasattr(block, "text"))


class AnthropicProvider(BaseProvider):
    provider_name = "anthropic"
    default_model = "claude-haiku-4-5-20251001"
    known_models: ClassVar[list[str]] = [
        "claude-opus-5",
        "claude-sonnet-5",
        "claude-haiku-4-5-20251001",
    ]
    models_url = "https://docs.anthropic.com/en/docs/about-claude/models"

    def __init__(
        self,
        model: str | None = None,
        debug: bool = False,
        api_key: str | None = None,
    ):
        super().__init__(model=model, debug=debug)
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not self.api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is required. Set it as an environment variable.")
        self.input_tokens: int = 0
        self.output_tokens: int = 0

    def _build_actual_system(self, system: str, template: str) -> str:
        actual_system = system
        if template:
            actual_system += f"\n\nYou MUST return a valid JSON object matching this structure:\n{template}\nDO NOT include any other text."
        return actual_system

    def _build_messages(self, user: str, images: list[str] | None = None) -> list[dict]:
        content: list[dict] = [{"type": "text", "text": user}]
        if images:
            for img in images:
                content.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": _detect_image_media_type(img),
                            "data": img,
                        },
                    }
                )
        return [{"role": "user", "content": content}]

    def _complete(
        self,
        system: str,
        user: str,
        response_model: Any | None = None,
        images: list[str] | None = None,
    ) -> str | dict[str, Any]:
        if _Anthropic is None:
            raise RuntimeError("anthropic package is required for AnthropicProvider. Install it with: uv add anthropic")

        template = self._get_example_json(response_model) if response_model else ""
        self._debug_print_request(template, system, user)

        actual_system = self._build_actual_system(system, template)
        messages = self._build_messages(user, images)

        try:
            client = _Anthropic(api_key=self.api_key)
            message = client.messages.create(
                model=self.model,
                max_tokens=_MAX_OUTPUT_TOKENS,
                system=actual_system,
                messages=messages,
            )
            self.input_tokens += message.usage.input_tokens
            self.output_tokens += message.usage.output_tokens
            content = _extract_text(message)
        except Exception as e:  # translating an arbitrary SDK error into a provider-specific message; the SDK's own exception surface isn't guaranteed stable across versions
            err = str(e)
            if "model" in err.lower() and ("not found" in err.lower() or "invalid" in err.lower()):
                logger.warning(
                    "Anthropic model lookup failed for %s: %s",
                    self.model,
                    e,
                    extra={
                        "run_context": "provider_model_not_found",
                        "source_location": self.model,
                    },
                )
                raise RuntimeError(
                    f"Anthropic model '{self.model}' not found. "
                    f"Known models: {self.known_models}. See {self.models_url}"
                ) from e
            logger.warning(
                "Anthropic API request failed for %s: %s",
                self.model,
                e,
                extra={
                    "run_context": "provider_api_error",
                    "source_location": self.model,
                },
            )
            raise RuntimeError(f"Anthropic API error: {e}") from e

        result = self._parse_json_response(content, response_model) if response_model else content
        self._debug_print_response(result)
        return result

    async def _acomplete(
        self,
        system: str,
        user: str,
        response_model: Any | None = None,
        images: list[str] | None = None,
    ) -> str | dict[str, Any]:
        if _AsyncAnthropic is None:
            raise RuntimeError("anthropic package is required for AnthropicProvider. Install it with: uv add anthropic")

        template = self._get_example_json(response_model) if response_model else ""
        self._debug_print_request(template, system, user)

        actual_system = self._build_actual_system(system, template)
        messages = self._build_messages(user, images)

        try:
            client = _AsyncAnthropic(api_key=self.api_key)
            message = await client.messages.create(
                model=self.model,
                max_tokens=_MAX_OUTPUT_TOKENS,
                system=actual_system,
                messages=messages,
            )
            self.input_tokens += message.usage.input_tokens
            self.output_tokens += message.usage.output_tokens
            content = _extract_text(message)
        except Exception as e:  # translating an arbitrary SDK error into a provider-specific message; the SDK's own exception surface isn't guaranteed stable across versions
            err = str(e)
            if "model" in err.lower() and ("not found" in err.lower() or "invalid" in err.lower()):
                logger.warning(
                    "Anthropic model lookup failed for %s: %s",
                    self.model,
                    e,
                    extra={
                        "run_context": "provider_model_not_found_async",
                        "source_location": self.model,
                    },
                )
                raise RuntimeError(
                    f"Anthropic model '{self.model}' not found. "
                    f"Known models: {self.known_models}. See {self.models_url}"
                ) from e
            logger.warning(
                "Anthropic API request failed for %s: %s",
                self.model,
                e,
                extra={
                    "run_context": "provider_api_error_async",
                    "source_location": self.model,
                },
            )
            raise RuntimeError(f"Anthropic API error: {e}") from e

        result = self._parse_json_response(content, response_model) if response_model else content
        self._debug_print_response(result)
        return result
