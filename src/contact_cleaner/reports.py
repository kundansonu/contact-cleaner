"""Generate and load JSON and CSV duplicate scan reports."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import DuplicatePair
from .storage import (
    REPORT_CSV_PATH,
    REPORT_JSON_PATH,
    ensure_app_dirs,
    read_json_file,
    write_json_secure,
    write_text_secure,
)

CSV_COLUMNS = [
    "confidence",
    "match_type",
    "contact_a",
    "contact_b",
    "shared_phone",
    "shared_email",
    "name_similarity",
    "company_match",
    "ai_result",
    "ai_confidence",
    "ai_reason",
    "recommended_action",
]


def write_reports(
    pairs: list[DuplicatePair],
    total_contacts: int,
    backend_name: str,
    icloud_likely: bool,
    notes_accessible: bool,
    ai_enabled: bool,
    ai_provider: str = "ollama",
    ai_model: str = "",
    default_region: str = "",
    warnings: list[str] | None = None,
    json_path: Path | None = None,
    csv_path: Path | None = None,
) -> tuple[Path, Path]:
    ensure_app_dirs()
    out_json = json_path or REPORT_JSON_PATH
    out_csv = csv_path or REPORT_CSV_PATH

    deterministic_count = sum(1 for p in pairs if p.match_type == "deterministic")
    ai_assisted_count = sum(1 for p in pairs if p.ai_assessment is not None)

    payload: dict[str, Any] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "backend": backend_name,
        "total_contacts": total_contacts,
        "deterministic_matches": deterministic_count,
        "ai_assisted_matches": ai_assisted_count,
        "total_duplicates": len(pairs),
        "icloud_likely": icloud_likely,
        "notes_accessible": notes_accessible,
        "ai_enabled": ai_enabled,
        "ai_provider": ai_provider if ai_enabled else "",
        "ai_model": ai_model,
        "default_region": default_region,
        "warnings": list(warnings or []),
        "pairs": [p.to_dict() for p in pairs],
    }
    write_json_secure(out_json, payload)

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    for p in pairs:
        ai = p.ai_assessment
        writer.writerow({
            "confidence": f"{p.confidence_level} ({p.score}%)",
            "match_type": p.match_type,
            "contact_a": p.contact_a.display_name(),
            "contact_b": p.contact_b.display_name(),
            "shared_phone": "; ".join(p.shared_phones),
            "shared_email": "; ".join(p.shared_emails),
            "name_similarity": f"{int(round(p.name_similarity * 100))}%",
            "company_match": "yes" if p.company_match else "no",
            "ai_result": ai.label() if ai else "",
            "ai_confidence": f"{ai.confidence}%" if ai else "",
            "ai_reason": ai.reason if ai else "",
            "recommended_action": p.recommended_action,
        })
    write_text_secure(out_csv, buf.getvalue())
    return out_json, out_csv


def load_report(json_path: Path | None = None) -> tuple[dict[str, Any], list[DuplicatePair]]:
    path = json_path or REPORT_JSON_PATH
    if not path.exists():
        raise FileNotFoundError(
            f"No scan report found at {path}. Run 'contact-cleaner scan' first."
        )
    data = read_json_file(path)
    pairs = [DuplicatePair.from_dict(item) for item in (data.get("pairs") or [])]
    return data, pairs
