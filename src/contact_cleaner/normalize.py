"""Country-aware phone, email, name, address, company, and URL normalization."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from urllib.parse import urlparse

from .models import PostalAddress

try:
    import phonenumbers  # type: ignore[import-untyped]

    HAS_PHONENUMBERS = True
except ImportError:
    phonenumbers = None  # type: ignore[assignment]
    HAS_PHONENUMBERS = False

# Minimal calling-code table for offline fallback when `phonenumbers` is not installed.
# (Does not assume every country uses 10 digits — checks sensible per-country length ranges.)
_COUNTRY_CALLING_CODES: dict[str, tuple[str, tuple[int, int], str]] = {
    # region: (calling_code, (min_nsn, max_nsn), trunk_prefix)
    "IN": ("91", (10, 10), "0"),
    "US": ("1", (10, 10), "1"),
    "CA": ("1", (10, 10), "1"),
    "GB": ("44", (9, 10), "0"),
    "AU": ("61", (9, 9), "0"),
    "DE": ("49", (7, 12), "0"),
    "FR": ("33", (9, 9), "0"),
    "JP": ("81", (9, 11), "0"),
    "SG": ("65", (8, 8), ""),
    "AE": ("971", (8, 9), "0"),
    "NL": ("31", (9, 9), "0"),
    "BR": ("55", (10, 11), "0"),
    "ZA": ("27", (9, 9), "0"),
    "CN": ("86", (10, 11), "0"),
}

_KNOWN_CALLING_PREFIXES = sorted(
    {info[0] for info in _COUNTRY_CALLING_CODES.values()}
    | {
        "39", "34", "41", "46", "47", "48", "52", "60", "62", "63", "64", "66",
        "82", "84", "90", "92", "94", "95", "353", "358", "852", "886", "966",
    },
    key=len,
    reverse=True,
)

_FREEMAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.in", "outlook.com",
    "hotmail.com", "live.com", "icloud.com", "me.com", "mac.com",
    "protonmail.com", "proton.me", "aol.com", "mail.com", "zoho.com",
    "rediffmail.com", "gmx.com", "yandex.com",
})

_NOISE_SUFFIX_RE = re.compile(
    r"(?:\s*[-–—/|]\s*|\s+\()(?:work|home|office|mobile|cell|personal|business|main|old|new|backup|temp|whatsapp|i?phone)\)?$",
    re.IGNORECASE,
)

_COMPANY_SUFFIX_RE = re.compile(
    r"\b(?:inc|incorporated|llc|ltd|limited|pvt|private|corp|corporation|co|company|gmbh|ag|sa|llp|plc)\.?$",
    re.IGNORECASE,
)

_EXT_RE = re.compile(r"(?:ext\.?|x|#)\s*\d+$", re.IGNORECASE)
_NON_DIGIT_RE = re.compile(r"\D+")
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class NormalizedPhone:
    raw: str
    canonical: str  # e.g. "+919000000001" or digits-only if country unknown
    country_code: str  # e.g. "91" or ""
    national_digits: str  # significant national digits without trunk prefix
    has_explicit_country: bool
    is_valid_length: bool


def normalize_phone(raw: str, default_region: str = "US") -> NormalizedPhone | None:
    """Normalize a phone number using `phonenumbers` when installed, with a country-aware fallback."""
    if not raw or not raw.strip():
        return None
    cleaned = _EXT_RE.sub("", raw.strip()).strip()
    if not cleaned:
        return None

    has_explicit = cleaned.startswith("+") or cleaned.startswith("00")
    region = (default_region or "US").upper()

    if HAS_PHONENUMBERS and phonenumbers is not None:
        try:
            candidate = cleaned
            if candidate.startswith("00") and not candidate.startswith("+"):
                candidate = "+" + candidate[2:]
            parsed = phonenumbers.parse(candidate, None if candidate.startswith("+") else region)
            nsn = str(parsed.national_number)
            cc = str(parsed.country_code) if parsed.country_code else ""
            if len(nsn) < 6:
                return None
            is_possible = phonenumbers.is_possible_number(parsed)
            canonical = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
            return NormalizedPhone(
                raw=raw,
                canonical=canonical,
                country_code=cc,
                national_digits=nsn,
                has_explicit_country=has_explicit,
                is_valid_length=is_possible,
            )
        except Exception:
            # Fall through to country-aware fallback parser for unusual formats
            pass

    digits = _NON_DIGIT_RE.sub("", cleaned)
    if len(digits) < 6:
        return None

    # Handle international exit prefix 00 -> +
    if cleaned.startswith("00") and len(digits) > 8:
        digits = digits[2:]
        has_explicit = True

    if has_explicit:
        for prefix in _KNOWN_CALLING_PREFIXES:
            if digits.startswith(prefix) and len(digits) - len(prefix) >= 6:
                nsn = digits[len(prefix):]
                # Remove accidental trunk zero after country code (e.g., +44 (0) 20...)
                if prefix in ("44", "91", "61", "49", "33", "81", "31", "27", "86") and nsn.startswith("0"):
                    nsn = nsn.lstrip("0")
                return NormalizedPhone(
                    raw=raw,
                    canonical=f"+{prefix}{nsn}",
                    country_code=prefix,
                    national_digits=nsn,
                    has_explicit_country=True,
                    is_valid_length=6 <= len(nsn) <= 13,
                )
        return NormalizedPhone(
            raw=raw,
            canonical=f"+{digits}",
            country_code="",
            national_digits=digits,
            has_explicit_country=True,
            is_valid_length=7 <= len(digits) <= 15,
        )

    # No explicit country code: apply default region rules carefully
    region_info = _COUNTRY_CALLING_CODES.get(region)
    if region_info:
        cc, (min_len, max_len), trunk = region_info
        nsn = digits
        if trunk and nsn.startswith(trunk) and len(nsn) == max_len + len(trunk):
            nsn = nsn[len(trunk):]
        elif nsn.startswith(cc) and min_len <= len(nsn) - len(cc) <= max_len:
            # e.g. "919000000001" entered without "+"
            nsn = nsn[len(cc):]
            return NormalizedPhone(
                raw=raw,
                canonical=f"+{cc}{nsn}",
                country_code=cc,
                national_digits=nsn,
                has_explicit_country=True,
                is_valid_length=True,
            )
        if min_len <= len(nsn) <= max_len:
            return NormalizedPhone(
                raw=raw,
                canonical=f"+{cc}{nsn}",
                country_code=cc,
                national_digits=nsn,
                has_explicit_country=False,
                is_valid_length=True,
            )

    # Generic fallback (do not force a 10-digit assumption)
    stripped = digits.lstrip("0") if len(digits) > 7 else digits
    return NormalizedPhone(
        raw=raw,
        canonical=stripped,
        country_code="",
        national_digits=stripped,
        has_explicit_country=False,
        is_valid_length=7 <= len(stripped) <= 15,
    )


def phones_match(a: NormalizedPhone, b: NormalizedPhone) -> str:
    """Return 'exact', 'possible', or 'none' for two normalized phone numbers."""
    if not a.is_valid_length or not b.is_valid_length:
        return "none"
    if a.canonical == b.canonical:
        if a.has_explicit_country and b.has_explicit_country:
            return "exact"
        if a.country_code and a.country_code == b.country_code:
            return "exact"
        return "exact"
    # If both have explicit DIFFERENT country codes, they are NOT the same number
    if a.has_explicit_country and b.has_explicit_country:
        if a.country_code and b.country_code and a.country_code != b.country_code:
            return "none"
        return "none"
    # One has an explicit country code and the other does not: check national digits
    if (
        len(a.national_digits) >= 7
        and len(b.national_digits) >= 7
        and a.national_digits == b.national_digits
    ):
        return "possible"
    return "none"


def normalize_email(raw: str) -> str:
    """Trim whitespace and lowercase email for exact case-insensitive comparison."""
    if not raw:
        return ""
    cleaned = raw.strip().lower()
    if "@" not in cleaned:
        return ""
    return cleaned


def email_domain(email: str) -> str:
    norm = normalize_email(email)
    if not norm or "@" not in norm:
        return ""
    return norm.rsplit("@", 1)[1]


def is_freemail_domain(domain: str) -> bool:
    return domain.lower() in _FREEMAIL_DOMAINS


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalize_name(raw: str, strip_noise: bool = False) -> str:
    """Normalize names: strip accents, lowercase, unify separators and punctuation."""
    if not raw:
        return ""
    text = strip_accents(raw).lower().strip()
    if strip_noise:
        # Strip suffixes like " - Work" or " (Home)" repeatedly if nested
        for _ in range(2):
            updated = _NOISE_SUFFIX_RE.sub("", text).strip()
            if updated == text:
                break
            text = updated
    # Convert separators (-, _, .) into spaces so Alex-Rivera == Alex Rivera
    text = text.replace("-", " ").replace("_", " ").replace(".", " ")
    text = _PUNCT_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


def compact_name(raw: str) -> str:
    """Remove all whitespace so 'AlexRivera' matches 'Alex Rivera'."""
    return normalize_name(raw, strip_noise=True).replace(" ", "")


def phonetic_key(text: str) -> str:
    """Lightweight Soundex-inspired phonetic key for fast blocking on ASCII name tokens."""
    norm = normalize_name(text, strip_noise=True)
    if not norm:
        return ""
    parts = []
    trans = str.maketrans({
        "b": "1", "f": "1", "p": "1", "v": "1",
        "c": "2", "g": "2", "j": "2", "k": "2", "q": "2", "s": "2", "x": "2", "z": "2",
        "d": "3", "t": "3",
        "l": "4",
        "m": "5", "n": "5",
        "r": "6",
    })
    for token in norm.split():
        alpha = "".join(ch for ch in token if "a" <= ch <= "z")
        if not alpha:
            continue
        head = alpha[0]
        tail = alpha[1:].translate(trans)
        deduped = []
        prev = ""
        for ch in tail:
            if ch in "123456" and ch != prev:
                deduped.append(ch)
            prev = ch
        parts.append((head + "".join(deduped))[:4].ljust(4, "0"))
    return "-".join(parts[:3])


def normalize_company(raw: str) -> str:
    """Normalize company names and trim common legal suffixes."""
    if not raw:
        return ""
    text = strip_accents(raw).lower().strip()
    text = text.replace("&", " and ")
    text = _PUNCT_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    while True:
        trimmed = _COMPANY_SUFFIX_RE.sub("", text).strip()
        if trimmed == text or not trimmed:
            break
        text = trimmed
    return text


def normalize_address(addr: PostalAddress) -> str:
    raw = " ".join([addr.street, addr.city, addr.state, addr.postal_code, addr.country])
    text = strip_accents(raw).lower()
    text = _PUNCT_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


def normalize_url(raw: str) -> str:
    if not raw or not raw.strip():
        return ""
    text = raw.strip()
    if "://" not in text:
        text = "https://" + text
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/").lower()
    if not host:
        return ""
    return f"{host}{path}"


def name_similarity(name_a: str, name_b: str) -> float:
    """Explainable fuzzy name similarity in [0.0, 1.0].

    Handles case, accents, punctuation, word order, compact names ('AlexRivera'),
    noise suffixes ('Alex Rivera - Work'), and initials ('Alex R' vs 'Alex Rivera').
    """
    raw_a = normalize_name(name_a, strip_noise=False)
    raw_b = normalize_name(name_b, strip_noise=False)
    if not raw_a or not raw_b:
        return 0.0
    if raw_a == raw_b:
        return 1.0

    clean_a = normalize_name(name_a, strip_noise=True)
    clean_b = normalize_name(name_b, strip_noise=True)
    if clean_a and clean_b and clean_a == clean_b:
        # Slight penalty when noise suffix differed so it's flagged clearly
        return 0.94

    comp_a = clean_a.replace(" ", "")
    comp_b = clean_b.replace(" ", "")
    if comp_a and comp_b and comp_a == comp_b:
        return 0.96

    seq_clean = SequenceMatcher(None, clean_a, clean_b).ratio()
    seq_comp = SequenceMatcher(None, comp_a, comp_b).ratio()

    tokens_a = clean_a.split()
    tokens_b = clean_b.split()
    sorted_a = " ".join(sorted(tokens_a))
    sorted_b = " ".join(sorted(tokens_b))
    seq_sorted = SequenceMatcher(None, sorted_a, sorted_b).ratio()

    # Handle initial match: e.g. "alex r" vs "alex rivera"
    initial_score = 0.0
    if len(tokens_a) >= 2 and len(tokens_b) >= 2:
        key_a = (len(tokens_a), sum(len(t) for t in tokens_a))
        key_b = (len(tokens_b), sum(len(t) for t in tokens_b))
        short_t, long_t = (tokens_a, tokens_b) if key_a <= key_b else (tokens_b, tokens_a)
        if len(short_t) == 2 and len(long_t) >= 2:
            if short_t[0] == long_t[0] and long_t[-1].startswith(short_t[1]):
                initial_score = 0.86 if len(short_t[1]) == 1 else 0.91
            elif short_t[1] == long_t[-1] and long_t[0].startswith(short_t[0]):
                initial_score = 0.85

    # Handle single-token prefix subset ("Alex" vs "Alex Rivera")
    subset_score = 0.0
    set_a, set_b = set(tokens_a), set(tokens_b)
    if set_a and set_b and (set_a.issubset(set_b) or set_b.issubset(set_a)):
        overlap = len(set_a & set_b) / max(len(set_a), len(set_b))
        if overlap >= 0.5:
            subset_score = 0.72 + 0.16 * overlap

    return max(seq_clean, seq_comp, seq_sorted, initial_score, subset_score)
