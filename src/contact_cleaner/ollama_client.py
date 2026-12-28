"""Localhost-only Ollama HTTP client for ambiguous duplicate evaluation."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any

from .config import DEFAULT_OLLAMA_ENDPOINT, PrivacyError, validate_localhost_endpoint
from .models import AIAssessment, Contact

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


class OllamaError(RuntimeError):
    """Raised when the local Ollama service or model cannot be reached/used."""


def _build_local_opener() -> urllib.request.OpenerDirector:
    """Create a urllib opener that bypasses ALL system HTTP/HTTPS proxies."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _minimal_contact_payload(contact: Contact) -> dict[str, Any]:
    """Include only necessary fields for AI disambiguation (omit IDs, notes, social URLs)."""
    payload: dict[str, Any] = {
        "name": contact.display_name(),
        "company": contact.company,
        "phones": [p.value for p in contact.phones],
        "emails": [e.value for e in contact.emails],
        "addresses": [a.format_one_line() for a in contact.addresses if a.format_one_line()],
    }
    if contact.job_title:
        payload["job_title"] = contact.job_title
    if contact.birthday:
        payload["birthday"] = contact.birthday.format_str()
    return payload


def build_prompt(contact_a: Contact, contact_b: Contact, strict_retry: bool = False) -> str:
    task_payload = {
        "task": "Determine whether these two contact records are probably the same real person.",
        "contact_a": _minimal_contact_payload(contact_a),
        "contact_b": _minimal_contact_payload(contact_b),
    }
    instruction = (
        "Analyze the two contact records below and return ONLY valid JSON with exact keys:\n"
        '{"same_person": true | false | "uncertain", "confidence": 0-100, "reason": "short explanation"}\n'
        "Be conservative: shared family/office phones or similar names alone may NOT mean the same person.\n"
        "Do not include markdown code fences or extra text."
    )
    if strict_retry:
        instruction += '\nCRITICAL: Output ONLY a single JSON object starting with { and ending with }. "same_person" must be true, false, or "uncertain".'
    return f"{instruction}\n\n{json.dumps(task_payload, ensure_ascii=False, indent=2)}"


def parse_ai_response(raw_text: str, model: str = "") -> AIAssessment | None:
    """Strictly parse and validate Ollama JSON output. Returns None if invalid."""
    if not raw_text or not raw_text.strip():
        return None

    text = raw_text.strip()
    data: Any = None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = _JSON_BLOCK_RE.search(text)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None

    if not isinstance(data, dict):
        return None
    if "same_person" not in data or "confidence" not in data or "reason" not in data:
        return None

    raw_same = data["same_person"]
    if isinstance(raw_same, bool):
        same_person: bool | str = raw_same
    elif isinstance(raw_same, str):
        lowered = raw_same.strip().lower()
        if lowered == "uncertain":
            same_person = "uncertain"
        elif lowered == "true":
            same_person = True
        elif lowered == "false":
            same_person = False
        else:
            return None
    else:
        return None

    raw_conf = data["confidence"]
    if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
        return None
    confidence = int(round(raw_conf))
    if confidence < 0 or confidence > 100:
        return None

    raw_reason = data["reason"]
    if not isinstance(raw_reason, str) or not raw_reason.strip():
        return None
    reason = raw_reason.strip()[:400]

    return AIAssessment(
        same_person=same_person,
        confidence=confidence,
        reason=reason,
        model=model,
        raw_valid=True,
    )


def list_models_cli() -> tuple[bool, list[str], str]:
    """Check `ollama list` CLI output without downloading any models."""
    ollama_bin = shutil.which("ollama")
    if not ollama_bin:
        return False, [], "The 'ollama' CLI was not found in PATH."
    try:
        proc = subprocess.run(
            [ollama_bin, "list"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception as exc:
        return False, [], f"Could not run 'ollama list': {exc}"

    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        return False, [], f"'ollama list' failed: {stderr or 'Ollama daemon may not be running.'}"

    models: list[str] = []
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    for line in lines[1:]:  # Skip header row (NAME ID SIZE MODIFIED)
        name = line.split()[0]
        if name:
            models.append(name)
    return True, models, ""


class LocalOllamaClient:
    """Strict localhost-only Ollama client (never connects externally, never auto-pulls)."""

    def __init__(
        self,
        endpoint: str = DEFAULT_OLLAMA_ENDPOINT,
        model: str = "",
        timeout_seconds: int = 60,
    ) -> None:
        self.endpoint = validate_localhost_endpoint(endpoint)
        self.model = model.strip()
        self.timeout_seconds = timeout_seconds
        self._opener = _build_local_opener()

    def _request_json(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        # Re-validate on every request as defense-in-depth against mutation
        base = validate_localhost_endpoint(self.endpoint)
        url = f"{base}{path}"
        headers = {"Content-Type": "application/json"}
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
        try:
            with self._opener.open(req, timeout=self.timeout_seconds) as resp:
                raw = resp.read().decode("utf-8")
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise OllamaError("Unexpected non-object JSON response from Ollama.")
                return parsed
        except PrivacyError:
            raise
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace").strip() if exc.fp else str(exc)
            raise OllamaError(f"Ollama HTTP {exc.code}: {detail[:200]}") from exc
        except urllib.error.URLError as exc:
            raise OllamaError(
                f"Cannot reach local Ollama at {self.endpoint}. Start Ollama locally (e.g., `ollama serve` or open the Ollama app)."
            ) from exc
        except json.JSONDecodeError as exc:
            raise OllamaError(f"Invalid JSON envelope from Ollama: {exc}") from exc

    def list_models(self) -> list[str]:
        """List locally installed models via `GET /api/tags` (fallback to `ollama list`)."""
        try:
            data = self._request_json("/api/tags")
            models = []
            for item in data.get("models") or []:
                if isinstance(item, dict) and item.get("name"):
                    models.append(str(item["name"]))
            if models:
                return models
        except OllamaError:
            pass

        ok, cli_models, err = list_models_cli()
        if not ok:
            raise OllamaError(err)
        return cli_models

    def resolve_and_verify_model(self) -> str:
        """Verify Ollama is reachable and the configured model exists locally. Never downloads models."""
        # Prefer checking CLI first per user guidance
        cli_ok, cli_models, cli_err = list_models_cli()
        http_models: list[str] = []
        http_error = ""
        try:
            data = self._request_json("/api/tags")
            http_models = [str(m["name"]) for m in (data.get("models") or []) if isinstance(m, dict) and m.get("name")]
        except OllamaError as exc:
            http_error = str(exc)

        if http_error:
            raise OllamaError(http_error)

        available = http_models or (cli_models if cli_ok else [])
        if not available:
            hint = "No local Ollama models are installed. Pull one manually first (e.g., `ollama pull llama3.2:3b`)."
            if not cli_ok and cli_err:
                hint = f"{cli_err} {hint}"
            raise OllamaError(hint)

        if not self.model:
            raise OllamaError(
                "No Ollama model is configured.\n"
                f"Available local models: {', '.join(available)}\n"
                "Configure one with:\n"
                f"  contact-cleaner config --model {available[0]}\n"
                "or:\n"
                f'  export CONTACT_CLEANER_MODEL="{available[0]}"'
            )

        # Exact match or tag-less match (e.g. "llama3.2" matching "llama3.2:latest")
        if self.model in available:
            return self.model
        for candidate in available:
            if candidate.split(":", 1)[0] == self.model:
                self.model = candidate
                return self.model

        raise OllamaError(
            f"Configured model '{self.model}' is not installed locally.\n"
            f"Available local models: {', '.join(available)}\n"
            "contact-cleaner will NOT download models automatically.\n"
            f"Choose an installed model with `contact-cleaner config --model {available[0]}` "
            f"or pull it yourself with `ollama pull {self.model}`."
        )

    def _generate_once(self, prompt: str) -> str:
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.0},
        }
        response = self._request_json("/api/generate", body=payload)
        return str(response.get("response") or "")

    def evaluate_pair(self, contact_a: Contact, contact_b: Contact) -> AIAssessment:
        """Evaluate an ambiguous contact pair, retrying once on invalid JSON."""
        prompt = build_prompt(contact_a, contact_b, strict_retry=False)
        raw = self._generate_once(prompt)
        parsed = parse_ai_response(raw, model=self.model)
        if parsed is not None:
            return parsed

        # Retry once with stricter JSON instruction
        retry_prompt = build_prompt(contact_a, contact_b, strict_retry=True)
        raw_retry = self._generate_once(retry_prompt)
        parsed_retry = parse_ai_response(raw_retry, model=self.model)
        if parsed_retry is not None:
            return parsed_retry

        return AIAssessment(
            same_person="uncertain",
            confidence=0,
            reason="Ollama returned invalid JSON twice; treating result as uncertain.",
            model=self.model,
            raw_valid=False,
        )
