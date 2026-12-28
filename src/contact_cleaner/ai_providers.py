"""Optional online AI providers (opt-in only) plus unified factory with local Ollama default."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from typing import Any

from .config import (
    DEFAULT_ALLOWED_HOSTS,
    DEFAULT_OLLAMA_ENDPOINT,
    PROVIDER_API_KEY_ENVS,
    PROVIDER_DEFAULT_MODELS,
    PrivacyError,
)
from .models import AIAssessment, Contact
from .ollama_client import (
    LocalOllamaClient,
    OllamaError,
    build_prompt,
    parse_ai_response,
)


class AIProviderError(OllamaError):
    """Raised when a configured AI provider fails or is misconfigured."""


def find_api_key(provider: str) -> tuple[str, str]:
    """Return (api_key, env_var_name) from environment variables. Never reads or logs secrets to disk."""
    for env_name in PROVIDER_API_KEY_ENVS.get(provider, ()):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val, env_name
    return "", ""


def is_cloud_provider(provider: str, endpoint: str = "") -> bool:
    if provider == "ollama":
        return False
    if provider == "openai-compatible" and endpoint:
        host = (urllib.parse.urlparse(endpoint).hostname or "").lower()
        if host in DEFAULT_ALLOWED_HOSTS:
            return False
    return True


def _redact_secret(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "[REDACTED]")
    return text


def _post_json(
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    timeout_seconds: int,
    secret: str = "",
) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8")
    req_headers = {"Content-Type": "application/json", **headers}
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise AIProviderError("Unexpected non-object JSON response from AI provider.")
            return parsed
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip() if exc.fp else str(exc)
        safe_detail = _redact_secret(detail, secret)[:240]
        raise AIProviderError(f"AI provider HTTP {exc.code}: {safe_detail}") from exc
    except urllib.error.URLError as exc:
        safe_reason = _redact_secret(str(exc.reason), secret)
        raise AIProviderError(f"Failed to reach AI provider: {safe_reason}") from exc
    except json.JSONDecodeError as exc:
        raise AIProviderError(f"Invalid JSON envelope from AI provider: {exc}") from exc


class BaseCloudAIClient(ABC):
    provider_name: str = ""
    display_name: str = ""

    def __init__(self, model: str = "", endpoint: str = "", timeout_seconds: int = 60) -> None:
        self.model = (model or PROVIDER_DEFAULT_MODELS.get(self.provider_name, "")).strip()
        self.endpoint = endpoint.strip().rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.api_key = ""
        self.api_key_env = ""

    def resolve_and_verify_model(self) -> str:
        key, env_name = find_api_key(self.provider_name)
        if not key:
            expected = " or ".join(PROVIDER_API_KEY_ENVS.get(self.provider_name, ("CONTACT_CLEANER_API_KEY",)))
            raise AIProviderError(
                f"No API key found for provider '{self.provider_name}'.\n"
                f"Set it in your environment (keys are never saved to reports or logs):\n"
                f'  export {expected.split(" or ")[0]}="your-api-key"'
            )
        self.api_key = key
        self.api_key_env = env_name
        if not self.model:
            raise AIProviderError(
                f"No model configured for provider '{self.provider_name}'.\n"
                f"Set one with: contact-cleaner config --provider {self.provider_name} --model <model-name>"
            )
        return self.model

    @abstractmethod
    def _generate_once(self, prompt: str) -> str:
        raise NotImplementedError

    def evaluate_pair(self, contact_a: Contact, contact_b: Contact) -> AIAssessment:
        prompt = build_prompt(contact_a, contact_b, strict_retry=False)
        raw = self._generate_once(prompt)
        parsed = parse_ai_response(raw, model=f"{self.provider_name}:{self.model}")
        if parsed is not None:
            return parsed

        retry_prompt = build_prompt(contact_a, contact_b, strict_retry=True)
        raw_retry = self._generate_once(retry_prompt)
        parsed_retry = parse_ai_response(raw_retry, model=f"{self.provider_name}:{self.model}")
        if parsed_retry is not None:
            return parsed_retry

        return AIAssessment(
            same_person="uncertain",
            confidence=0,
            reason=f"{self.display_name} returned invalid JSON twice; treating result as uncertain.",
            model=f"{self.provider_name}:{self.model}",
            raw_valid=False,
        )


class GeminiClient(BaseCloudAIClient):
    """Google Gemini API client (explicit opt-in only; sends key via header, never URL query string)."""

    provider_name = "gemini"
    display_name = "Google Gemini"
    DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

    def _generate_once(self, prompt: str) -> str:
        base = self.endpoint or self.DEFAULT_BASE_URL
        safe_model = urllib.parse.quote(self.model, safe="-._")
        url = f"{base}/models/{safe_model}:generateContent"
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        headers = {"x-goog-api-key": self.api_key}
        resp = _post_json(url, body, headers=headers, timeout_seconds=self.timeout_seconds, secret=self.api_key)
        candidates = resp.get("candidates") or []
        if not candidates or not isinstance(candidates[0], dict):
            return ""
        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        return "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))


class OpenAIClient(BaseCloudAIClient):
    """OpenAI or OpenAI-compatible Chat Completions API client (explicit opt-in only)."""

    provider_name = "openai"
    display_name = "OpenAI"
    DEFAULT_BASE_URL = "https://api.openai.com/v1"

    def __init__(
        self,
        model: str = "",
        endpoint: str = "",
        timeout_seconds: int = 60,
        compatible_mode: bool = False,
    ) -> None:
        if compatible_mode:
            self.provider_name = "openai-compatible"
            self.display_name = "OpenAI-compatible API"
        super().__init__(model=model, endpoint=endpoint, timeout_seconds=timeout_seconds)

    def resolve_and_verify_model(self) -> str:
        if self.provider_name == "openai-compatible":
            if not self.endpoint:
                raise AIProviderError(
                    "Provider 'openai-compatible' requires --endpoint (or `contact-cleaner config --endpoint https://...`)."
                )
            parsed = urllib.parse.urlparse(self.endpoint)
            is_local = (parsed.hostname or "").lower() in DEFAULT_ALLOWED_HOSTS
            if parsed.scheme != "https" and not (parsed.scheme == "http" and is_local):
                raise PrivacyError(
                    f"Remote AI endpoints must use HTTPS (got '{self.endpoint}')."
                )
            # Local OpenAI-compatible servers (e.g., LM Studio / vLLM) may not require a key
            if is_local:
                key, env_name = find_api_key(self.provider_name)
                self.api_key = key or "local-no-key"
                self.api_key_env = env_name
                if not self.model:
                    raise AIProviderError("Set --model for your openai-compatible server.")
                return self.model
        return super().resolve_and_verify_model()

    def _generate_once(self, prompt: str) -> str:
        base = self.endpoint or self.DEFAULT_BASE_URL
        url = f"{base}/chat/completions" if not base.endswith("/chat/completions") else base
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
        }
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        resp = _post_json(url, body, headers=headers, timeout_seconds=self.timeout_seconds, secret=self.api_key)
        choices = resp.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return ""
        msg = choices[0].get("message") or {}
        return str(msg.get("content") or "")


class AnthropicClient(BaseCloudAIClient):
    """Anthropic Messages API client (explicit opt-in only)."""

    provider_name = "anthropic"
    display_name = "Anthropic Claude"
    DEFAULT_BASE_URL = "https://api.anthropic.com/v1"

    def _generate_once(self, prompt: str) -> str:
        base = self.endpoint or self.DEFAULT_BASE_URL
        url = f"{base}/messages"
        body = {
            "model": self.model,
            "max_tokens": 300,
            "temperature": 0.0,
            "messages": [{"role": "user", "content": prompt}],
        }
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }
        resp = _post_json(url, body, headers=headers, timeout_seconds=self.timeout_seconds, secret=self.api_key)
        content = resp.get("content") or []
        return "".join(str(block.get("text") or "") for block in content if isinstance(block, dict))


def create_ai_client(
    provider: str,
    model: str = "",
    endpoint: str = "",
    timeout_seconds: int = 60,
) -> LocalOllamaClient | BaseCloudAIClient:
    prov = (provider or "ollama").strip().lower()
    if prov == "ollama":
        return LocalOllamaClient(
            endpoint=endpoint or DEFAULT_OLLAMA_ENDPOINT,
            model=model,
            timeout_seconds=timeout_seconds,
        )
    if prov == "gemini":
        return GeminiClient(model=model, endpoint=endpoint, timeout_seconds=timeout_seconds)
    if prov == "openai":
        return OpenAIClient(model=model, endpoint=endpoint, timeout_seconds=timeout_seconds)
    if prov == "anthropic":
        return AnthropicClient(model=model, endpoint=endpoint, timeout_seconds=timeout_seconds)
    if prov == "openai-compatible":
        return OpenAIClient(
            model=model,
            endpoint=endpoint,
            timeout_seconds=timeout_seconds,
            compatible_mode=True,
        )
    raise AIProviderError(f"Unsupported AI provider: {prov}")
