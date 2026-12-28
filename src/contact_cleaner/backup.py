"""Timestamped vCard backup creation, manifest metadata, listing, and safe restore."""

from __future__ import annotations

import hashlib
import os
import platform
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .backend import ContactsBackend
from .storage import BACKUPS_DIR, ensure_dir_secure, read_json_file, write_json_secure


@dataclass
class BackupRecord:
    vcf_path: Path
    manifest_path: Path
    manifest: dict[str, Any]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def create_backup(
    backend: ContactsBackend,
    backups_dir: Path | None = None,
    reason: str = "manual",
) -> BackupRecord:
    """Create a timestamped .vcf backup and matching JSON manifest."""
    target_dir = ensure_dir_secure(backups_dir or BACKUPS_DIR)
    timestamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    stem = f"contacts-{timestamp}"
    vcf_path = target_dir / f"{stem}.vcf"
    manifest_path = target_dir / f"{stem}.manifest.json"

    # Handle two backups taken within the same second without overwriting
    counter = 1
    while vcf_path.exists() or manifest_path.exists():
        stem = f"contacts-{timestamp}-{counter}"
        vcf_path = target_dir / f"{stem}.vcf"
        manifest_path = target_dir / f"{stem}.manifest.json"
        counter += 1

    result = backend.export_vcf(vcf_path)
    try:
        os.chmod(vcf_path, 0o600)
    except OSError:
        pass

    checksum = _sha256_file(vcf_path)
    file_size = vcf_path.stat().st_size

    manifest: dict[str, Any] = {
        "backup_file": vcf_path.name,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "reason": reason,
        "backend": backend.name,
        "contact_count": result.get("count"),
        "notes_accessible": result.get("notes_accessible"),
        "warnings": list(result.get("warnings") or []),
        "sha256": checksum,
        "size_bytes": file_size,
        "tool_version": __version__,
        "macos_version": platform.mac_ver()[0] or platform.platform(),
    }
    write_json_secure(manifest_path, manifest)
    return BackupRecord(vcf_path=vcf_path, manifest_path=manifest_path, manifest=manifest)


def list_backups(backups_dir: Path | None = None) -> list[BackupRecord]:
    target_dir = backups_dir or BACKUPS_DIR
    if not target_dir.exists():
        return []
    records: list[BackupRecord] = []
    for vcf_path in sorted(target_dir.glob("contacts-*.vcf"), reverse=True):
        manifest_path = target_dir / f"{vcf_path.stem}.manifest.json"
        manifest: dict[str, Any] = {}
        if manifest_path.exists():
            try:
                loaded = read_json_file(manifest_path)
                if isinstance(loaded, dict):
                    manifest = loaded
            except Exception:
                manifest = {}
        records.append(BackupRecord(vcf_path=vcf_path, manifest_path=manifest_path, manifest=manifest))
    return records


def verify_backup_integrity(record: BackupRecord) -> tuple[bool, str]:
    if not record.vcf_path.exists():
        return False, "Backup vCard file is missing."
    expected = record.manifest.get("sha256")
    if not expected:
        return True, "No checksum in manifest (older backup)."
    actual = _sha256_file(record.vcf_path)
    if actual != expected:
        return False, f"SHA-256 mismatch! Expected {expected[:12]}..., got {actual[:12]}..."
    return True, "Checksum verified."


def restore_backup(
    backend: ContactsBackend,
    record: BackupRecord,
    backups_dir: Path | None = None,
) -> tuple[BackupRecord, dict[str, Any]]:
    """Create a safety backup of the current state, then import the chosen backup vCard."""
    ok, msg = verify_backup_integrity(record)
    if not ok:
        raise ValueError(f"Refusing to restore corrupted backup: {msg}")
    safety_backup = create_backup(backend, backups_dir=backups_dir, reason="pre-restore-safety")
    import_result = backend.import_vcf(record.vcf_path)
    return safety_backup, import_result
