"""Configuration management with strict localhost-only Ollama endpoint enforcement."""

from __future__ import annotations

import ipaddress
import locale
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .storage import APP_DIR, CONFIG_PATH, ensure_app_dirs, read_json_file, write_json_secure

DEFAULT_OLLAMA_ENDPOINT = "http://127.0.0.1:11434"
DEFAULT_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SUPPORTED_AI_PROVIDERS = ("ollama", "gemini", "openai", "anthropic", "openai-compatible")

PROVIDER_DEFAULT_MODELS: dict[str, str] = {
    "ollama": "",
    "gemini": "gemini-2.5-flash",
    "openai": "gpt-4o-mini",
    "anthropic": "claude-haiku-4-5",
    "openai-compatible": "",
}

PROVIDER_API_KEY_ENVS: dict[str, tuple[str, ...]] = {
    "ollama": (),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY", "CONTACT_CLEANER_API_KEY"),
    "openai": ("OPENAI_API_KEY", "CONTACT_CLEANER_API_KEY"),
    "anthropic": ("ANTHROPIC_API_KEY", "CONTACT_CLEANER_API_KEY"),
    "openai-compatible": ("CONTACT_CLEANER_API_KEY", "OPENAI_API_KEY"),
}


class PrivacyError(ValueError):
    """Raised when an operation attempts to use a non-localhost network endpoint."""


def validate_localhost_endpoint(endpoint: str) -> str:
    """Validate that an Ollama endpoint strictly targets localhost only."""
    cleaned = endpoint.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise PrivacyError(
            f"Unsupported endpoint scheme '{parsed.scheme}'. Only local http://127.0.0.1 or http://localhost endpoints are allowed."
        )
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise PrivacyError("Ollama endpoint is missing a hostname.")

    is_local = hostname in DEFAULT_ALLOWED_HOSTS
    if not is_local:
        try:
            addr = ipaddress.ip_address(hostname)
            is_local = addr.is_loopback
        except ValueError:
            is_local = False

    if not is_local:
        raise PrivacyError(
            f"Blocked non-local endpoint '{endpoint}'. For privacy, contact-cleaner only communicates with localhost Ollama (127.0.0.1 / localhost / ::1)."
        )
    return cleaned


def detect_default_region() -> str:
    """Best-effort detection of user's country code from macOS locale settings."""
    for env_key in ("CONTACT_CLEANER_REGION", "LC_ALL", "LC_MESSAGES", "LANG"):
        raw = os.environ.get(env_key, "").strip()
        if not raw:
            continue
        if env_key == "CONTACT_CLEANER_REGION" and len(raw) == 2 and raw.isalpha():
            return raw.upper()
        base = raw.split(".")[0].split("@")[0]
        if "_" in base:
            region = base.split("_", 1)[1]
            if len(region) == 2 and region.isalpha():
                return region.upper()
    try:
        loc = locale.getlocale()[0] or ""
        if "_" in loc:
            region = loc.split("_", 1)[1]
            if len(region) == 2 and region.isalpha():
                return region.upper()
    except Exception:
        pass
    return "US"


@dataclass
class AppConfig:
    ai_provider: str = "ollama"  # "ollama" (local default) | "gemini" | "openai" | "anthropic" | "openai-compatible"
    ollama_endpoint: str = DEFAULT_OLLAMA_ENDPOINT
    ollama_model: str = ""
    cloud_model: str = ""
    cloud_endpoint: str = ""
    default_region: str = ""
    ambiguous_min_score: int = 30
    ambiguous_max_score: int = 89
    min_report_score: int = 30
    ollama_timeout_seconds: int = 60
    max_block_size: int = 200
    ai_enabled_by_default: bool = True

    def resolved_region(self) -> str:
        return (self.default_region or detect_default_region()).upper()

    def resolved_provider(self, override: str | None = None) -> str:
        raw = (
            override
            or os.environ.get("CONTACT_CLEANER_PROVIDER", "").strip()
            or self.ai_provider
            or "ollama"
        ).strip().lower()
        if raw not in SUPPORTED_AI_PROVIDERS:
            raise ValueError(
                f"Unsupported AI provider '{raw}'. Choose one of: {', '.join(SUPPORTED_AI_PROVIDERS)}."
            )
        return raw

    def resolved_model(self, override: str | None = None, provider: str | None = None) -> str:
        if override and override.strip():
            return override.strip()
        env_model = os.environ.get("CONTACT_CLEANER_MODEL", "").strip()
        if env_model:
            return env_model
        prov = self.resolved_provider(provider)
        if prov == "ollama":
            return self.ollama_model.strip()
        return self.cloud_model.strip() or PROVIDER_DEFAULT_MODELS.get(prov, "")

    def resolved_endpoint(self, override: str | None = None, provider: str | None = None) -> str:
        prov = self.resolved_provider(provider)
        if prov == "ollama":
            raw = (
                override
                or os.environ.get("CONTACT_CLEANER_OLLAMA_ENDPOINT", "").strip()
                or self.ollama_endpoint
                or DEFAULT_OLLAMA_ENDPOINT
            )
            return validate_localhost_endpoint(raw)
        raw = (
            override
            or os.environ.get("CONTACT_CLEANER_AI_ENDPOINT", "").strip()
            or self.cloud_endpoint
            or ""
        ).strip().rstrip("/")
        if raw:
            parsed = urlparse(raw)
            is_local = (parsed.hostname or "").lower() in DEFAULT_ALLOWED_HOSTS
            if parsed.scheme != "https" and not (parsed.scheme == "http" and is_local):
                raise PrivacyError(
                    f"Remote AI endpoints must use HTTPS (got '{raw}'). Plain HTTP is only allowed for localhost."
                )
        return raw

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppConfig:
        defaults = cls()
        endpoint = validate_localhost_endpoint(str(data.get("ollama_endpoint") or defaults.ollama_endpoint))
        provider = str(data.get("ai_provider") or defaults.ai_provider).strip().lower()
        if provider not in SUPPORTED_AI_PROVIDERS:
            provider = "ollama"
        return cls(
            ai_provider=provider,
            ollama_endpoint=endpoint,
            ollama_model=str(data.get("ollama_model") or ""),
            cloud_model=str(data.get("cloud_model") or ""),
            cloud_endpoint=str(data.get("cloud_endpoint") or "").strip().rstrip("/"),
            default_region=str(data.get("default_region") or "").upper(),
            ambiguous_min_score=int(data.get("ambiguous_min_score", defaults.ambiguous_min_score)),
            ambiguous_max_score=int(data.get("ambiguous_max_score", defaults.ambiguous_max_score)),
            min_report_score=int(data.get("min_report_score", defaults.min_report_score)),
            ollama_timeout_seconds=int(data.get("ollama_timeout_seconds", defaults.ollama_timeout_seconds)),
            max_block_size=int(data.get("max_block_size", defaults.max_block_size)),
            ai_enabled_by_default=bool(data.get("ai_enabled_by_default", defaults.ai_enabled_by_default)),
        )


def load_config(config_path: Path | None = None) -> AppConfig:
    path = config_path or CONFIG_PATH
    if not path.exists():
        return AppConfig(default_region=detect_default_region())
    raw = read_json_file(path)
    if not isinstance(raw, dict):
        return AppConfig(default_region=detect_default_region())
    return AppConfig.from_dict(raw)


def save_config(cfg: AppConfig, config_path: Path | None = None) -> Path:
    validate_localhost_endpoint(cfg.ollama_endpoint)
    ensure_app_dirs()
    path = config_path or CONFIG_PATH
    write_json_secure(path, cfg.to_dict())
    return path


def get_app_dir() -> Path:
    return APP_DIR
