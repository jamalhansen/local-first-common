import json
from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest
from pydantic import BaseModel

from local_first_common.cli import resolve_provider
from local_first_common.providers import PROVIDERS
from local_first_common.providers.anthropic import AnthropicProvider
from local_first_common.providers.base import BaseProvider
from local_first_common.providers.deepseek import DeepSeekProvider
from local_first_common.providers.errors import ModelNotFoundError
from local_first_common.providers.gemini import GeminiProvider
from local_first_common.providers.groq import GroqProvider
from local_first_common.providers.ollama import OllamaProvider


class SampleOutput(BaseModel):
    title: str
    score: int
    tags: list[str]


SAMPLE_JSON = json.dumps({"title": "Test", "score": 8, "tags": ["a", "b"]})


class TestProvidersDict:
    def test_all_providers_registered(self):
        assert set(PROVIDERS.keys()) == {
            "ollama",
            "local",
            "anthropic",
            "claude-code",
            "gemini",
            "groq",
            "deepseek",
        }

    def test_local_alias_is_ollama(self):
        assert PROVIDERS["local"] is OllamaProvider

    def test_each_value_is_base_provider_subclass(self):
        for name, cls in PROVIDERS.items():
            assert issubclass(cls, BaseProvider), f"{name} is not a BaseProvider subclass"

    def test_resolve_provider_returns_mock_provider_for_no_llm(self):
        provider = resolve_provider(provider_name="ollama", no_llm=True)
        assert provider.__class__.__name__ == "MockProvider"
        assert provider.model == "mock"

    def test_each_provider_class_provider_name_matches_its_registry_key(self):
        """provider_name is what gets passed to tracking.log_run(provider=...)
        -- must match PROVIDERS' own keys or processing_log and the dispatch
        table would disagree about what a provider is called."""
        for name, cls in PROVIDERS.items():
            if name == "local":
                continue  # deliberate alias for OllamaProvider, whose real provider_name is "ollama"
            assert cls.provider_name == name


class TestBaseProvider:
    def test_cannot_instantiate_directly(self):
        with pytest.raises(TypeError):
            BaseProvider()  # pyright: ignore[reportAbstractUsage]  # instantiating the ABC on purpose

    def test_default_model_used_when_no_model_given(self):
        class Concrete(BaseProvider):
            default_model = "my-model"
            known_models: ClassVar[list] = []
            models_url = "http://example.com"

            def _complete(self, system, user, response_model=None, images=None):
                return ""

            async def _acomplete(self, system, user, response_model=None, images=None):
                return ""

        p = Concrete()
        assert p.model == "my-model"

    def test_custom_model_overrides_default(self):
        class Concrete(BaseProvider):
            default_model = "my-model"
            known_models: ClassVar[list] = []
            models_url = "http://example.com"

            def _complete(self, system, user, response_model=None, images=None):
                return ""

            async def _acomplete(self, system, user, response_model=None, images=None):
                return ""

        p = Concrete(model="custom")
        assert p.model == "custom"

    def test_get_example_json_produces_valid_json(self):
        class Concrete(BaseProvider):
            default_model = "x"
            known_models: ClassVar[list] = []
            models_url = "http://example.com"

            def _complete(self, system, user, response_model=None, images=None):
                return ""

            async def _acomplete(self, system, user, response_model=None, images=None):
                return ""

        p = Concrete()
        result = p._get_example_json(SampleOutput)
        parsed = json.loads(result)
        assert "title" in parsed
        assert "score" in parsed
        assert "tags" in parsed
        assert isinstance(parsed["tags"], list)

    def test_parse_json_response_clean_json(self):
        class Concrete(BaseProvider):
            default_model = "x"
            known_models: ClassVar[list] = []
            models_url = "http://example.com"

            def _complete(self, system, user, response_model=None, images=None):
                return ""

            async def _acomplete(self, system, user, response_model=None, images=None):
                return ""

        p = Concrete()
        result = p._parse_json_response(SAMPLE_JSON, SampleOutput)
        assert result["title"] == "Test"

    def test_parse_json_response_extracts_from_prose(self):
        class Concrete(BaseProvider):
            default_model = "x"
            known_models: ClassVar[list] = []
            models_url = "http://example.com"

            def _complete(self, system, user, response_model=None, images=None):
                return ""

            async def _acomplete(self, system, user, response_model=None, images=None):
                return ""

        p = Concrete()
        wrapped = f"Here is the output:\n{SAMPLE_JSON}\nHope that helps."
        result = p._parse_json_response(wrapped, SampleOutput)
        assert result["score"] == 8


class TestBaseProviderRateLimit:
    """Rate-limit retry behaviour in BaseProvider.complete()."""

    def _make_provider(self, responses):
        """Return a concrete provider whose _complete cycles through responses."""
        call_count = {"n": 0}

        class Concrete(BaseProvider):
            default_model = "x"
            known_models: ClassVar[list] = []
            models_url = "http://example.com"

            def _complete(self, system, user, response_model=None, images=None):
                resp = responses[min(call_count["n"], len(responses) - 1)]
                call_count["n"] += 1
                if isinstance(resp, Exception):
                    raise resp
                return resp

            async def _acomplete(self, system, user, response_model=None, images=None):
                return self._complete(system, user, response_model=response_model, images=images)

        return Concrete(), call_count

    def test_is_rate_limit_error_detects_429(self):
        class Concrete(BaseProvider):
            default_model = "x"
            known_models: ClassVar[list] = []
            models_url = ""

            def _complete(self, *a, **kw):
                return ""

            async def _acomplete(self, *a, **kw):
                return ""

        p = Concrete()
        assert p._is_rate_limit_error(RuntimeError("429 Too Many Requests")) is True
        assert p._is_rate_limit_error(RuntimeError("500 Internal Server Error")) is False

    def test_retries_on_429_then_succeeds(self):
        rate_err = RuntimeError("429 Too Many Requests")
        provider, call_count = self._make_provider([rate_err, rate_err, "ok"])

        with patch("time.sleep"):
            result = provider.complete("sys", "usr", rate_limit_retries=3)

        assert result == "ok"
        assert call_count["n"] == 3

    def test_raises_after_exhausting_rate_limit_retries(self):
        rate_err = RuntimeError("429 Too Many Requests")
        provider, call_count = self._make_provider([rate_err, rate_err, rate_err, rate_err])

        with patch("time.sleep"), pytest.raises(RuntimeError, match="429"):
            provider.complete("sys", "usr", rate_limit_retries=2)

        assert call_count["n"] == 3  # initial + 2 retries

    def test_does_not_sleep_on_non_rate_limit_error(self):
        provider, _ = self._make_provider([RuntimeError("500 Server Error")])

        with patch("time.sleep") as mock_sleep, pytest.raises(RuntimeError, match="500"):
            provider.complete("sys", "usr", rate_limit_retries=3)

        mock_sleep.assert_not_called()

    def test_backoff_waits_double_each_time(self):
        rate_err = RuntimeError("429 Too Many Requests")
        provider, _ = self._make_provider([rate_err, rate_err, rate_err, "ok"])

        with patch("time.sleep") as mock_sleep:
            provider.complete("sys", "usr", rate_limit_retries=3)

        wait_times = [call.args[0] for call in mock_sleep.call_args_list]
        assert wait_times == [5, 10, 20]

    def test_rate_limit_not_retried_as_json_error(self):
        """A 429 that exhausts rate_limit_retries should not trigger max_retries injection."""
        rate_err = RuntimeError("429 Too Many Requests")
        provider, call_count = self._make_provider([rate_err] * 10)

        with patch("time.sleep"), pytest.raises(RuntimeError, match="429"):
            provider.complete("sys", "usr", max_retries=2, rate_limit_retries=1)

        # rate_limit_retries=1 means 2 calls per max_retries attempt,
        # but 429 should NOT trigger the JSON-retry outer loop — just 2 calls total
        assert call_count["n"] == 2

    def test_policy_helpers_for_retry_decisions(self):
        class Concrete(BaseProvider):
            default_model = "x"
            known_models: ClassVar[list] = []
            models_url = ""

            def _complete(self, *a, **kw):
                return ""

            async def _acomplete(self, *a, **kw):
                return ""

        p = Concrete()
        rate_error = RuntimeError("429 Too Many Requests")
        other_error = RuntimeError("500")

        assert p._rate_limit_wait_seconds(0) == 5
        assert p._rate_limit_wait_seconds(2) == 20
        assert p._should_retry_rate_limit(rate_error, attempt=0, rate_limit_retries=2)
        assert not p._should_retry_rate_limit(rate_error, attempt=2, rate_limit_retries=2)
        assert p._should_retry_schema(other_error, attempt=0, max_retries=1)
        assert not p._should_retry_schema(rate_error, attempt=0, max_retries=1)

    def test_build_retry_prompt_includes_error_context(self):
        class Concrete(BaseProvider):
            default_model = "x"
            known_models: ClassVar[list] = []
            models_url = ""

            def _complete(self, *a, **kw):
                return ""

            async def _acomplete(self, *a, **kw):
                return ""

        p = Concrete()
        prompt = p._build_retry_prompt("Original", RuntimeError("bad json"))
        assert "Original" in prompt
        assert "bad json" in prompt
        assert "Please fix the response to match the schema exactly." in prompt


class TestBaseProviderOutputModes:
    def _make_provider(self, responses, **kwargs):
        call_count = {"n": 0}

        class Concrete(BaseProvider):
            default_model = "x"
            known_models: ClassVar[list] = []
            models_url = "http://example.com"

            def __init__(self, **inner_kwargs):
                super().__init__(**inner_kwargs)

            def _complete(self, system, user, response_model=None, images=None):
                resp = responses[min(call_count["n"], len(responses) - 1)]
                call_count["n"] += 1
                if isinstance(resp, Exception):
                    raise resp
                return resp

            async def _acomplete(self, system, user, response_model=None, images=None):
                return self._complete(system, user, response_model=response_model, images=images)

        return Concrete(**kwargs), call_count

    def test_rate_limit_status_uses_report_callback(self):
        messages = []
        provider, _ = self._make_provider(
            [RuntimeError("429 Too Many Requests"), "ok"],
            report_callback=messages.append,
            interactive_output=False,
        )

        with patch("time.sleep"):
            result = provider.complete("sys", "usr", rate_limit_retries=2)

        assert result == "ok"
        assert any("Rate limited" in msg for msg in messages)

    def test_non_interactive_output_suppresses_print(self):
        provider, _ = self._make_provider(
            [RuntimeError("429 Too Many Requests"), "ok"],
            interactive_output=False,
        )

        with patch("time.sleep"), patch("builtins.print") as mock_print:
            provider.complete("sys", "usr", rate_limit_retries=2)

        mock_print.assert_not_called()

    def test_debug_output_can_be_collected_via_callback(self):
        messages = []
        provider, _ = self._make_provider(
            ["ok"],
            debug=True,
            report_callback=messages.append,
            interactive_output=False,
        )

        provider._debug_print_request("template", "system", "user")
        provider._debug_print_response({"ok": True})

        assert any("DEBUG: PROMPT" in msg for msg in messages)
        assert any("DEBUG: RESPONSE" in msg for msg in messages)


class TestOllamaProvider:
    def test_default_model(self):
        p = OllamaProvider()
        assert p.model == "phi4-mini"

    def test_custom_model(self):
        p = OllamaProvider(model="llama3")
        assert p.model == "llama3"

    def test_complete_returns_string_without_response_model(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"response": "hello world"}

        with patch("local_first_common.providers.ollama.httpx.Client") as mock_cls:
            ctx = MagicMock()
            ctx.__enter__ = MagicMock(return_value=ctx)
            ctx.__exit__ = MagicMock(return_value=False)
            ctx.post.return_value = mock_resp
            mock_cls.return_value = ctx

            result = OllamaProvider().complete("sys", "usr")

        assert result == "hello world"

    def test_complete_returns_dict_with_response_model(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"response": SAMPLE_JSON}

        with patch("local_first_common.providers.ollama.httpx.Client") as mock_cls:
            ctx = MagicMock()
            ctx.__enter__ = MagicMock(return_value=ctx)
            ctx.__exit__ = MagicMock(return_value=False)
            ctx.post.return_value = mock_resp
            mock_cls.return_value = ctx

            result = OllamaProvider().complete("sys", "usr", response_model=SampleOutput)

        assert isinstance(result, SampleOutput)
        assert result.title == "Test"

    def test_model_not_found_raises_runtime_error(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 404

        with patch("local_first_common.providers.ollama.httpx.Client") as mock_cls:
            ctx = MagicMock()
            ctx.__enter__ = MagicMock(return_value=ctx)
            ctx.__exit__ = MagicMock(return_value=False)
            ctx.post.return_value = mock_resp
            mock_cls.return_value = ctx

            p = OllamaProvider(model="no-such-model")
            p._get_installed_model_names = MagicMock(return_value=["llama3"])

            with pytest.raises(ModelNotFoundError, match="not found"):
                p.complete("sys", "usr")

    def test_get_installed_model_names_smoke(self):
        p = OllamaProvider()
        p._get_model_info = MagicMock(return_value=[{"name": "phi4-mini"}, {"name": "llama3"}])
        assert p._get_installed_model_names() == ["phi4-mini", "llama3"]


class TestAnthropicProvider:
    def test_missing_api_key_raises(self, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
            AnthropicProvider(api_key=None)

    def test_default_model(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        p = AnthropicProvider()
        assert p.model == AnthropicProvider.default_model

    def test_complete_returns_string(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        mock_content = MagicMock()
        mock_content.text = "hello"
        mock_message = MagicMock()
        mock_message.content = [mock_content]

        with patch("local_first_common.providers.anthropic._Anthropic") as mock_cls:
            mock_client = MagicMock()
            mock_client.messages.create.return_value = mock_message
            mock_cls.return_value = mock_client

            result = AnthropicProvider().complete("sys", "usr")

        assert result == "hello"

    def test_complete_leaves_room_for_reasoning_in_max_tokens(self, monkeypatch):
        # Hidden reasoning counts against max_tokens; 4096 truncated long JSON replies.
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        mock_content = MagicMock()
        mock_content.text = "hello"
        mock_message = MagicMock()
        mock_message.content = [mock_content]

        with patch("local_first_common.providers.anthropic._Anthropic") as mock_cls:
            mock_client = MagicMock()
            mock_client.messages.create.return_value = mock_message
            mock_cls.return_value = mock_client

            AnthropicProvider().complete("sys", "usr")

        assert mock_client.messages.create.call_args.kwargs["max_tokens"] >= 16000

    def test_complete_returns_dict_with_response_model(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        mock_content = MagicMock()
        mock_content.text = SAMPLE_JSON
        mock_message = MagicMock()
        mock_message.content = [mock_content]

        with patch("local_first_common.providers.anthropic._Anthropic") as mock_cls:
            mock_client = MagicMock()
            mock_client.messages.create.return_value = mock_message
            mock_cls.return_value = mock_client

            result = AnthropicProvider().complete("sys", "usr", response_model=SampleOutput)

        assert isinstance(result, SampleOutput)
        assert result.title == "Test"


class TestDetectImageMediaType:
    def _b64(self, raw: bytes) -> str:
        import base64

        return base64.b64encode(raw).decode()

    def test_detects_png(self):
        from local_first_common.providers.anthropic import _detect_image_media_type

        assert _detect_image_media_type(self._b64(b"\x89PNG\r\n\x1a\n" + b"rest")) == "image/png"

    def test_detects_jpeg(self):
        from local_first_common.providers.anthropic import _detect_image_media_type

        assert _detect_image_media_type(self._b64(b"\xff\xd8\xff" + b"rest")) == "image/jpeg"

    def test_detects_gif(self):
        from local_first_common.providers.anthropic import _detect_image_media_type

        assert _detect_image_media_type(self._b64(b"GIF89a" + b"rest")) == "image/gif"

    def test_detects_webp(self):
        from local_first_common.providers.anthropic import _detect_image_media_type

        raw = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"rest"
        assert _detect_image_media_type(self._b64(raw)) == "image/webp"

    def test_unrecognized_format_falls_back_to_jpeg(self):
        from local_first_common.providers.anthropic import _detect_image_media_type

        assert _detect_image_media_type(self._b64(b"not a real image")) == "image/jpeg"

    def test_malformed_base64_falls_back_to_jpeg(self):
        from local_first_common.providers.anthropic import _detect_image_media_type

        assert _detect_image_media_type("!!!not base64!!!") == "image/jpeg"

    def test_build_messages_uses_detected_type(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        png_b64 = self._b64(b"\x89PNG\r\n\x1a\n" + b"rest")

        messages = AnthropicProvider()._build_messages("describe this", images=[png_b64])

        image_block = messages[0]["content"][1]
        assert image_block["source"]["media_type"] == "image/png"
        assert image_block["source"]["data"] == png_b64


class TestGroqProvider:
    def test_missing_api_key_raises(self, monkeypatch):
        monkeypatch.delenv("GROQ_API_KEY", raising=False)
        with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
            GroqProvider(api_key=None)

    def test_default_model(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "test-key")
        p = GroqProvider()
        assert p.model == GroqProvider.default_model

    def test_complete_returns_dict_with_response_model(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "test-key")
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"choices": [{"message": {"content": SAMPLE_JSON}}]}

        with patch("local_first_common.providers.groq.httpx.Client") as mock_cls:
            ctx = MagicMock()
            ctx.__enter__ = MagicMock(return_value=ctx)
            ctx.__exit__ = MagicMock(return_value=False)
            ctx.post.return_value = mock_resp
            mock_cls.return_value = ctx

            result = GroqProvider().complete("sys", "usr", response_model=SampleOutput)

        assert isinstance(result, SampleOutput)
        assert result.score == 8


class TestDeepSeekProvider:
    def test_missing_api_key_raises(self, monkeypatch):
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
            DeepSeekProvider(api_key=None)

    def test_default_model(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        p = DeepSeekProvider()
        assert p.model == "deepseek-chat"


class TestGeminiProvider:
    def test_missing_api_key_raises(self, monkeypatch):
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
            GeminiProvider(api_key=None)

    def test_default_model(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        p = GeminiProvider()
        assert p.model == "gemini-2.0-flash"

    def test_images_are_base64_decoded_before_part_from_bytes(self, monkeypatch):
        """images= is documented (and every other provider expects) a base64-encoded
        string, but Part.from_bytes wants raw bytes -- decode at the boundary rather
        than pushing the SDK's specific convention onto every caller."""
        import base64
        import sys
        import types as pytypes

        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        raw_image_bytes = b"\x89PNG\r\n\x1a\nfakepngdata"
        img_b64 = base64.b64encode(raw_image_bytes).decode("ascii")

        captured_parts = []

        fake_part = MagicMock()
        fake_part.from_bytes = MagicMock(side_effect=lambda data, mime_type: captured_parts.append(data) or MagicMock())
        fake_types_module = pytypes.ModuleType("google.genai.types")
        fake_types_module.Part = fake_part  # pyright: ignore[reportAttributeAccessIssue]  # building a fake module
        fake_types_module.GenerateContentConfig = MagicMock(return_value=MagicMock())  # pyright: ignore[reportAttributeAccessIssue]  # building a fake module

        fake_response = MagicMock()
        fake_response.text = "a description"
        fake_client = MagicMock()
        fake_client.models.generate_content = MagicMock(return_value=fake_response)
        fake_genai_module = pytypes.ModuleType("google.genai")
        fake_genai_module.Client = MagicMock(return_value=fake_client)  # pyright: ignore[reportAttributeAccessIssue]  # building a fake module
        fake_genai_module.types = fake_types_module  # pyright: ignore[reportAttributeAccessIssue]  # building a fake module

        fake_google_module = pytypes.ModuleType("google")
        fake_google_module.genai = fake_genai_module  # pyright: ignore[reportAttributeAccessIssue]  # building a fake module

        with patch.dict(
            sys.modules,
            {
                "google": fake_google_module,
                "google.genai": fake_genai_module,
                "google.genai.types": fake_types_module,
            },
        ):
            provider = GeminiProvider()
            result = provider._complete("system", "user", images=[img_b64])

        assert result == "a description"
        assert captured_parts == [raw_image_bytes]


class TestOllamaVisionRecommendation:
    def _provider(self, monkeypatch, models, caps):
        from local_first_common.providers.ollama import OllamaProvider

        p = OllamaProvider()
        monkeypatch.setattr(p, "_get_model_info", lambda: [{"name": n} for n in models])
        monkeypatch.setattr(p, "_capabilities", lambda name: caps.get(name, []))
        return p

    def test_prefers_known_vision_models(self, monkeypatch):
        p = self._provider(monkeypatch, ["nomic-embed-text", "llava:7b"], {})
        assert p.recommend_model("vision") == "llava:7b"

    def test_falls_back_to_a_model_ollama_reports_as_vision_capable(self, monkeypatch):
        p = self._provider(
            monkeypatch,
            ["nomic-embed-text", "phi4", "gemma4:latest"],
            {"gemma4:latest": ["completion", "vision"], "nomic-embed-text": ["embedding"]},
        )
        assert p.recommend_model("vision") == "gemma4:latest"

    def test_never_picks_an_arbitrary_non_vision_model(self, monkeypatch):
        p = self._provider(monkeypatch, ["nomic-embed-text", "phi4"], {"nomic-embed-text": ["embedding"]})
        assert p.recommend_model("vision") == p.default_model
