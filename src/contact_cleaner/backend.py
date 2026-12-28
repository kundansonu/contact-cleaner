"""Contacts backend abstraction: native macOS Contacts.framework bridge and safe mock backend."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import Contact
from .storage import read_json_file, write_json_secure


class ContactsBackendError(RuntimeError):
    """Raised when reading or updating contacts fails."""

    def __init__(self, message: str, code: str = "backend_error", hint: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


@dataclass
class BackendFetchResult:
    contacts: list[Contact]
    notes_accessible: bool = True
    containers: list[dict[str, str]] = field(default_factory=list)
    icloud_likely: bool = False
    warnings: list[str] = field(default_factory=list)


@dataclass
class BackendStatus:
    authorized: bool
    authorization_status: str
    contact_count: int | None
    notes_accessible: bool | None
    containers: list[dict[str, str]]
    icloud_likely: bool
    message: str
    backend_name: str


class ContactsBackend(ABC):
    name: str = "abstract"

    @abstractmethod
    def status(self) -> BackendStatus:
        raise NotImplementedError

    @abstractmethod
    def fetch_all(self) -> BackendFetchResult:
        raise NotImplementedError

    @abstractmethod
    def export_vcf(self, output_path: Path) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def apply_merge(
        self,
        keep_id: str,
        remove_id: str,
        updated_contact: Contact,
        update_notes: bool = True,
    ) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def import_vcf(self, vcf_path: Path) -> dict[str, Any]:
        raise NotImplementedError


def _find_bridge_binary() -> Path | None:
    env_bin = os.environ.get("CONTACT_CLEANER_BRIDGE", "").strip()
    if env_bin:
        candidate = Path(env_bin)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    repo_root = Path(__file__).resolve().parents[2]
    candidates = [
        repo_root / "bin" / "contacts-bridge",
        Path.home() / ".local" / "share" / "contact-cleaner" / "bin" / "contacts-bridge",
        Path("/usr/local/share/contact-cleaner/bin/contacts-bridge"),
        Path("/opt/homebrew/share/contact-cleaner/bin/contacts-bridge"),
    ]
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


_JXA_MERGE_SCRIPT = r"""
ObjC.import("Foundation");

function readJSONFile(path) {
  const nsStr = $.NSString.stringWithContentsOfFileEncodingError(path, $.NSUTF8StringEncoding, null);
  if (!nsStr || nsStr.isNil()) {
    throw new Error("Could not read merge payload file.");
  }
  return JSON.parse(ObjC.unwrap(nsStr));
}

function findPersonById(app, targetId) {
  let matches = app.people.whose({ id: targetId })();
  if (matches.length > 0) return matches[0];

  // Fallback for IDs with/without :ABPerson suffix
  const altId = targetId.endsWith(":ABPerson")
    ? targetId.slice(0, -":ABPerson".length)
    : targetId + ":ABPerson";
  matches = app.people.whose({ id: altId })();
  if (matches.length > 0) return matches[0];

  return null;
}

function normDigits(s) {
  return String(s || "").replace(/\D+/g, "");
}

function normText(s) {
  return String(s || "").trim().toLowerCase();
}

function run(argv) {
  const payload = readJSONFile(argv[0]);
  const app = Application("Contacts");
  app.includeStandardAdditions = false;

  const keepId = String(payload.keep_id || "");
  const removeId = String(payload.remove_id || "");
  if (!keepId || !removeId || keepId === removeId) {
    throw new Error("Invalid keep_id / remove_id in JXA merge payload.");
  }

  const keepPerson = findPersonById(app, keepId);
  const removePerson = findPersonById(app, removeId);
  if (!keepPerson || !removePerson) {
    throw new Error("Could not locate one or both contacts in Contacts app (re-run scan).");
  }
  if (String(keepPerson.id()) === String(removePerson.id())) {
    throw new Error("Both IDs resolved to the same contact record.");
  }

  const u = payload.updated_fields || {};

  // Update scalar fields only when non-empty / changed
  function setIfDifferent(getter, setter, val) {
    const nextVal = String(val || "").trim();
    if (!nextVal) return;
    let cur = "";
    try { cur = String(getter() || ""); } catch (_) { cur = ""; }
    if (cur !== nextVal) {
      setter(nextVal);
    }
  }

  setIfDifferent(() => keepPerson.firstName(), (v) => { keepPerson.firstName = v; }, u.first_name);
  setIfDifferent(() => keepPerson.middleName(), (v) => { keepPerson.middleName = v; }, u.middle_name);
  setIfDifferent(() => keepPerson.lastName(), (v) => { keepPerson.lastName = v; }, u.last_name);
  setIfDifferent(() => keepPerson.title(), (v) => { keepPerson.title = v; }, u.name_prefix);
  setIfDifferent(() => keepPerson.suffix(), (v) => { keepPerson.suffix = v; }, u.name_suffix);
  setIfDifferent(() => keepPerson.nickname(), (v) => { keepPerson.nickname = v; }, u.nickname);
  setIfDifferent(() => keepPerson.organization(), (v) => { keepPerson.organization = v; }, u.company);
  setIfDifferent(() => keepPerson.jobTitle(), (v) => { keepPerson.jobTitle = v; }, u.job_title);
  setIfDifferent(() => keepPerson.department(), (v) => { keepPerson.department = v; }, u.department);

  // Birthday (only if survivor lacks one and merged payload has a full or month/day date)
  if (u.birthday && u.birthday.month && u.birthday.day) {
    let existingBday = null;
    try { existingBday = keepPerson.birthDate(); } catch (_) { existingBday = null; }
    if (!existingBday) {
      const yr = u.birthday.year ? Number(u.birthday.year) : 1604;
      const d = new Date(yr, Number(u.birthday.month) - 1, Number(u.birthday.day), 12, 0, 0);
      keepPerson.birthDate = d;
    }
  }

  // Append unique phones (skip exact text or full digit-sequence matches already on keepPerson)
  const existingPhones = new Set();
  for (const p of keepPerson.phones()) {
    try {
      const v = String(p.value() || "");
      existingPhones.add(normText(v));
      const d = normDigits(v);
      if (d.length >= 6) existingPhones.add(d);
    } catch (_) {}
  }
  for (const p of (u.phones || [])) {
    const val = String(p.value || "").trim();
    if (!val) continue;
    const d = normDigits(val);
    if (existingPhones.has(normText(val)) || (d.length >= 6 && existingPhones.has(d))) continue;
    keepPerson.phones.push(app.Phone({ label: String(p.label || "mobile"), value: val }));
    existingPhones.add(normText(val));
    if (d.length >= 6) existingPhones.add(d);
  }

  // Append unique emails
  const existingEmails = new Set();
  for (const e of keepPerson.emails()) {
    try { existingEmails.add(normText(e.value())); } catch (_) {}
  }
  for (const e of (u.emails || [])) {
    const val = String(e.value || "").trim();
    if (!val || existingEmails.has(normText(val))) continue;
    keepPerson.emails.push(app.Email({ label: String(e.label || "home"), value: val }));
    existingEmails.add(normText(val));
  }

  // Append unique addresses
  const existingAddrs = new Set();
  function addrKey(a) {
    return normText([a.street, a.city, a.state, a.postal_code || a.zip, a.country].filter(Boolean).join(" "));
  }
  for (const a of keepPerson.addresses()) {
    try {
      const k = addrKey({
        street: a.street(),
        city: a.city(),
        state: a.state(),
        zip: a.zip(),
        country: a.country(),
      });
      if (k) existingAddrs.add(k);
    } catch (_) {}
  }
  for (const a of (u.addresses || [])) {
    const k = addrKey(a);
    if (!k || existingAddrs.has(k)) continue;
    keepPerson.addresses.push(app.Address({
      label: String(a.label || "home"),
      street: String(a.street || ""),
      city: String(a.city || ""),
      state: String(a.state || ""),
      zip: String(a.postal_code || ""),
      country: String(a.country || ""),
      countryCode: String(a.iso_country_code || ""),
    }));
    existingAddrs.add(k);
  }

  // Append unique URLs
  const existingUrls = new Set();
  for (const url of keepPerson.urls()) {
    try { existingUrls.add(normText(url.value()).replace(/\/+$/, "")); } catch (_) {}
  }
  for (const url of (u.urls || [])) {
    const val = String(url.value || "").trim();
    const key = normText(val).replace(/\/+$/, "");
    if (!val || existingUrls.has(key)) continue;
    keepPerson.urls.push(app.Url({ label: String(url.label || "homepage"), value: val }));
    existingUrls.add(key);
  }

  // Append unique social profiles
  const existingSocial = new Set();
  for (const sp of keepPerson.socialProfiles()) {
    try {
      existingSocial.add(normText(sp.serviceName()) + "|" + normText(sp.userName()) + "|" + normText(sp.url()));
    } catch (_) {}
  }
  for (const sp of (u.social_profiles || [])) {
    const svc = String(sp.service || "");
    const usr = String(sp.username || "");
    const url = String(sp.url || "");
    const key = normText(svc) + "|" + normText(usr) + "|" + normText(url);
    if ((!usr && !url) || existingSocial.has(key)) continue;
    keepPerson.socialProfiles.push(app.SocialProfile({
      serviceName: svc,
      userName: usr,
      url: url,
    }));
    existingSocial.add(key);
  }

  // Preserve and merge notes from both records (Apple Contacts app has full notes access!)
  let keepNote = "";
  let removeNote = "";
  try { keepNote = String(keepPerson.note() || "").trim(); } catch (_) { keepNote = ""; }
  try { removeNote = String(removePerson.note() || "").trim(); } catch (_) { removeNote = ""; }
  if (removeNote && !keepNote.includes(removeNote)) {
    const donorName = String(removePerson.name() || "duplicate");
    keepPerson.note = keepNote
      ? (keepNote + "\n\n--- Merged from " + donorName + " ---\n" + removeNote)
      : removeNote;
  }

  // Remove donor and persist via Contacts.app
  app.delete(removePerson);
  app.save();

  return JSON.stringify({
    ok: true,
    message: "Merged contacts via Contacts app scripting bridge.",
    warnings: ["Used Contacts app fallback (osascript/JXA) to bypass macOS error 134092 and preserve notes."],
    count: 1,
    notes_accessible: true
  });
}
"""


def _apply_merge_via_jxa(keep_id: str, remove_id: str, updated_contact: Contact) -> dict[str, Any]:
    """Fallback merge via macOS Contacts.app JXA bridge (bypasses Cocoa error 134092)."""
    fd, tmp_path = tempfile.mkstemp(prefix="cc_merge_", suffix=".json")
    try:
        os.chmod(tmp_path, 0o600)
        payload = {
            "keep_id": keep_id,
            "remove_id": remove_id,
            "updated_fields": updated_contact.to_dict(),
        }
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)

        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", _JXA_MERGE_SCRIPT, tmp_path],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except Exception as exc:
        raise ContactsBackendError(f"JXA merge fallback failed to start: {exc}", code="jxa_error") from exc
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "Unknown osascript error").strip()
        hint = None
        if "-1743" in err or "not authorized" in err.lower() or "not permitted" in err.lower():
            hint = (
                "Grant Automation permission in: System Settings -> Privacy & Security -> Automation -> "
                "enable Contacts under Terminal (or iTerm/Warp/VS Code)."
            )
        raise ContactsBackendError(f"Contacts app fallback failed: {err}", code="jxa_error", hint=hint)

    try:
        data = json.loads(proc.stdout.strip())
    except json.JSONDecodeError as exc:
        raise ContactsBackendError(f"Unexpected output from Contacts app fallback: {exc}", code="jxa_error") from exc
    return data


class AppleContactsBackend(ContactsBackend):
    """Uses the compiled Swift Contacts.framework helper to access Apple Contacts natively."""

    name = "apple-contacts"

    def __init__(self, bridge_path: Path | None = None) -> None:
        self.bridge_path = bridge_path or _find_bridge_binary()

    def _require_bridge(self) -> Path:
        if not self.bridge_path or not self.bridge_path.is_file():
            raise ContactsBackendError(
                "Native macOS Contacts bridge binary ('contacts-bridge') was not found.",
                code="missing_bridge",
                hint="Run './install.sh' to compile native/contacts_bridge.swift with swiftc.",
            )
        return self.bridge_path

    def _run_bridge(self, args: list[str], stdin_payload: dict[str, Any] | None = None) -> dict[str, Any]:
        binary = self._require_bridge()
        stdin_text = json.dumps(stdin_payload) if stdin_payload is not None else None
        try:
            proc = subprocess.run(
                [str(binary), *args],
                input=stdin_text,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except Exception as exc:
            raise ContactsBackendError(f"Failed to run contacts-bridge: {exc}") from exc

        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout or "Unknown error").strip()
            code = "bridge_error"
            hint = None
            try:
                err_obj = json.loads(proc.stderr)
                if isinstance(err_obj, dict):
                    err_msg = str(err_obj.get("error") or err_msg)
                    code = str(err_obj.get("code") or code)
                    hint = err_obj.get("hint")
            except json.JSONDecodeError:
                pass
            raise ContactsBackendError(err_msg, code=code, hint=hint)

        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise ContactsBackendError(f"Invalid JSON from contacts-bridge: {exc}") from exc
        if not isinstance(data, dict):
            raise ContactsBackendError("Unexpected non-object response from contacts-bridge.")
        return data

    def status(self) -> BackendStatus:
        data = self._run_bridge(["status"])
        return BackendStatus(
            authorized=bool(data.get("authorized")),
            authorization_status=str(data.get("authorization_status") or "unknown"),
            contact_count=data.get("contact_count"),
            notes_accessible=data.get("notes_accessible"),
            containers=list(data.get("containers") or []),
            icloud_likely=bool(data.get("icloud_likely")),
            message=str(data.get("message") or ""),
            backend_name=self.name,
        )

    def fetch_all(self) -> BackendFetchResult:
        data = self._run_bridge(["export-json"])
        contacts = [Contact.from_dict(item) for item in (data.get("contacts") or [])]
        return BackendFetchResult(
            contacts=contacts,
            notes_accessible=bool(data.get("notes_accessible", True)),
            containers=list(data.get("containers") or []),
            icloud_likely=bool(data.get("icloud_likely", False)),
            warnings=list(data.get("warnings") or []),
        )

    def export_vcf(self, output_path: Path) -> dict[str, Any]:
        return self._run_bridge(["export-vcf", str(output_path)])

    def apply_merge(
        self,
        keep_id: str,
        remove_id: str,
        updated_contact: Contact,
        update_notes: bool = True,
    ) -> dict[str, Any]:
        payload = {
            "keep_id": keep_id,
            "remove_id": remove_id,
            "updated_fields": updated_contact.to_dict(),
            "update_notes": update_notes,
        }
        try:
            return self._run_bridge(["apply-merge"], stdin_payload=payload)
        except ContactsBackendError as exc:
            # macOS throws NSCocoaErrorDomain 134092 when unentitled CLI binaries update contacts
            # that contain notes. Seamlessly fall back to Contacts.app via JXA, which owns the
            # system entitlement and preserves notes cleanly.
            if exc.code == "notes_fault_134092" or "134092" in str(exc):
                return _apply_merge_via_jxa(keep_id, remove_id, updated_contact)
            raise

    def import_vcf(self, vcf_path: Path) -> dict[str, Any]:
        return self._run_bridge(["import-vcf", str(vcf_path)])


def _escape_vcard(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def _unescape_vcard(value: str) -> str:
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def contacts_to_vcard(contacts: list[Contact]) -> str:
    """Serialize contacts to RFC-compliant vCard 3.0 text (used by MockContactsBackend)."""
    blocks: list[str] = []
    for c in contacts:
        lines = ["BEGIN:VCARD", "VERSION:3.0"]
        lines.append(f"UID:{_escape_vcard(c.id)}")
        lines.append(
            f"N:{_escape_vcard(c.last_name)};{_escape_vcard(c.first_name)};"
            f"{_escape_vcard(c.middle_name)};{_escape_vcard(c.name_prefix)};{_escape_vcard(c.name_suffix)}"
        )
        lines.append(f"FN:{_escape_vcard(c.display_name())}")
        if c.nickname:
            lines.append(f"NICKNAME:{_escape_vcard(c.nickname)}")
        if c.company or c.department:
            lines.append(f"ORG:{_escape_vcard(c.company)};{_escape_vcard(c.department)}")
        if c.job_title:
            lines.append(f"TITLE:{_escape_vcard(c.job_title)}")
        for phone in c.phones:
            label = phone.label.upper() if phone.label else "VOICE"
            lines.append(f"TEL;TYPE={label}:{phone.value}")
        for email in c.emails:
            label = email.label.upper() if email.label else "INTERNET"
            lines.append(f"EMAIL;TYPE={label}:{email.value}")
        for addr in c.addresses:
            label = addr.label.upper() if addr.label else "HOME"
            lines.append(
                f"ADR;TYPE={label}:;;{_escape_vcard(addr.street)};{_escape_vcard(addr.city)};"
                f"{_escape_vcard(addr.state)};{_escape_vcard(addr.postal_code)};{_escape_vcard(addr.country)}"
            )
        if c.birthday:
            if c.birthday.year:
                lines.append(f"BDAY:{c.birthday.year:04d}-{c.birthday.month:02d}-{c.birthday.day:02d}")
            else:
                lines.append(f"BDAY:--{c.birthday.month:02d}-{c.birthday.day:02d}")
        for url in c.urls:
            lines.append(f"URL:{url.value}")
        if c.note:
            lines.append(f"NOTE:{_escape_vcard(c.note)}")
        for sp in c.social_profiles:
            svc = sp.service or "OTHER"
            target = sp.url or sp.username
            lines.append(f"X-SOCIALPROFILE;TYPE={svc}:{target}")
        lines.append("END:VCARD")
        blocks.append("\r\n".join(lines))
    return "\r\n".join(blocks) + ("\r\n" if blocks else "")


def vcard_to_contacts(text: str) -> list[Contact]:
    """Minimal vCard 3.0 parser for mock restore workflows and unit tests."""
    from .models import Birthday, LabeledValue, PostalAddress, SocialProfile

    contacts: list[Contact] = []
    current: dict[str, Any] | None = None
    unfolded_lines: list[str] = []
    for raw_line in text.splitlines():
        if raw_line.startswith((" ", "\t")) and unfolded_lines:
            unfolded_lines[-1] += raw_line[1:]
        else:
            unfolded_lines.append(raw_line)

    seq = 1
    for line in unfolded_lines:
        if line == "BEGIN:VCARD":
            current = {
                "phones": [], "emails": [], "addresses": [], "urls": [], "social_profiles": [],
            }
            continue
        if line == "END:VCARD":
            if current is not None:
                cid = current.get("id") or f"mock-imported-{seq}"
                seq += 1
                current["id"] = cid
                contacts.append(Contact.from_dict(current))
            current = None
            continue
        if current is None or ":" not in line:
            continue

        key_part, val = line.split(":", 1)
        parts = key_part.split(";")
        name = parts[0].upper()
        params = {}
        for p in parts[1:]:
            if "=" in p:
                pk, pv = p.split("=", 1)
                params[pk.upper()] = pv

        if name == "UID":
            current["id"] = _unescape_vcard(val)
        elif name == "FN":
            current["full_name"] = _unescape_vcard(val)
        elif name == "N":
            segs = val.split(";")
            current["last_name"] = _unescape_vcard(segs[0]) if len(segs) > 0 else ""
            current["first_name"] = _unescape_vcard(segs[1]) if len(segs) > 1 else ""
            current["middle_name"] = _unescape_vcard(segs[2]) if len(segs) > 2 else ""
            current["name_prefix"] = _unescape_vcard(segs[3]) if len(segs) > 3 else ""
            current["name_suffix"] = _unescape_vcard(segs[4]) if len(segs) > 4 else ""
        elif name == "NICKNAME":
            current["nickname"] = _unescape_vcard(val)
        elif name == "ORG":
            segs = val.split(";")
            current["company"] = _unescape_vcard(segs[0]) if len(segs) > 0 else ""
            current["department"] = _unescape_vcard(segs[1]) if len(segs) > 1 else ""
        elif name == "TITLE":
            current["job_title"] = _unescape_vcard(val)
        elif name == "TEL":
            current["phones"].append(LabeledValue(label=params.get("TYPE", ""), value=val).to_dict())
        elif name == "EMAIL":
            current["emails"].append(LabeledValue(label=params.get("TYPE", ""), value=val).to_dict())
        elif name == "ADR":
            segs = val.split(";")
            addr = PostalAddress(
                label=params.get("TYPE", ""),
                street=_unescape_vcard(segs[2]) if len(segs) > 2 else "",
                city=_unescape_vcard(segs[3]) if len(segs) > 3 else "",
                state=_unescape_vcard(segs[4]) if len(segs) > 4 else "",
                postal_code=_unescape_vcard(segs[5]) if len(segs) > 5 else "",
                country=_unescape_vcard(segs[6]) if len(segs) > 6 else "",
            )
            current["addresses"].append(addr.to_dict())
        elif name == "BDAY":
            if val.startswith("--") and len(val) >= 7:
                mm, dd = val[2:].split("-", 1)
                current["birthday"] = Birthday(year=None, month=int(mm), day=int(dd)).to_dict()
            elif len(val) >= 10 and "-" in val:
                yy, mm, dd = val[:10].split("-")
                current["birthday"] = Birthday(year=int(yy), month=int(mm), day=int(dd)).to_dict()
        elif name == "URL":
            current["urls"].append(LabeledValue(label=params.get("TYPE", ""), value=val).to_dict())
        elif name == "NOTE":
            current["note"] = _unescape_vcard(val)
        elif name == "X-SOCIALPROFILE":
            svc = params.get("TYPE", "")
            sp = SocialProfile(label=svc, service=svc, username="" if val.startswith("http") else val, url=val if val.startswith("http") else "")
            current["social_profiles"].append(sp.to_dict())
    return contacts


class MockContactsBackend(ContactsBackend):
    """JSON-backed mock Contacts database for safe offline testing without touching Apple Contacts."""

    name = "mock"

    def __init__(self, fixture_path: Path, icloud_likely: bool = False) -> None:
        self.fixture_path = Path(fixture_path)
        self.icloud_likely = icloud_likely

    def _load_contacts(self) -> list[Contact]:
        if not self.fixture_path.exists():
            raise ContactsBackendError(f"Mock contacts file not found: {self.fixture_path}", code="not_found")
        raw = read_json_file(self.fixture_path)
        items = raw.get("contacts", raw) if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            raise ContactsBackendError("Mock contacts JSON must be a list or an object with a 'contacts' list.")
        return [Contact.from_dict(item) for item in items]

    def _save_contacts(self, contacts: list[Contact]) -> None:
        write_json_secure(self.fixture_path, {"contacts": [c.to_dict() for c in contacts]})

    def status(self) -> BackendStatus:
        contacts = self._load_contacts()
        return BackendStatus(
            authorized=True,
            authorization_status="authorized",
            contact_count=len(contacts),
            notes_accessible=True,
            containers=[{"id": "mock-container", "name": f"Mock ({self.fixture_path.name})", "type": "local"}],
            icloud_likely=self.icloud_likely,
            message=f"Using mock Contacts file: {self.fixture_path}",
            backend_name=self.name,
        )

    def fetch_all(self) -> BackendFetchResult:
        contacts = self._load_contacts()
        return BackendFetchResult(
            contacts=contacts,
            notes_accessible=True,
            containers=[{"id": "mock-container", "name": f"Mock ({self.fixture_path.name})", "type": "local"}],
            icloud_likely=self.icloud_likely,
            warnings=[],
        )

    def export_vcf(self, output_path: Path) -> dict[str, Any]:
        from .storage import write_text_secure

        contacts = self._load_contacts()
        vcard = contacts_to_vcard(contacts)
        write_text_secure(output_path, vcard)
        return {
            "ok": True,
            "message": "Exported mock vCard backup successfully.",
            "warnings": [],
            "count": len(contacts),
            "notes_accessible": True,
        }

    def apply_merge(
        self,
        keep_id: str,
        remove_id: str,
        updated_contact: Contact,
        update_notes: bool = True,
    ) -> dict[str, Any]:
        if keep_id == remove_id:
            raise ContactsBackendError("keep_id and remove_id must differ.")
        contacts = self._load_contacts()
        keep_idx = next((i for i, c in enumerate(contacts) if c.id == keep_id), None)
        remove_idx = next((i for i, c in enumerate(contacts) if c.id == remove_id), None)
        if keep_idx is None or remove_idx is None:
            raise ContactsBackendError("Could not locate one or both contacts in mock store.", code="not_found")
        updated_copy = Contact.from_dict(updated_contact.to_dict())
        updated_copy.id = keep_id
        if not update_notes:
            updated_copy.note = contacts[keep_idx].note
        contacts[keep_idx] = updated_copy
        del contacts[remove_idx]
        self._save_contacts(contacts)
        return {"ok": True, "message": "Merged mock contacts successfully.", "warnings": [], "count": 1}

    def import_vcf(self, vcf_path: Path) -> dict[str, Any]:
        text = vcf_path.read_text(encoding="utf-8")
        imported = vcard_to_contacts(text)
        existing = self._load_contacts()
        existing_ids = {c.id for c in existing}
        added = 0
        for c in imported:
            if c.id not in existing_ids:
                existing.append(c)
                existing_ids.add(c.id)
                added += 1
        self._save_contacts(existing)
        return {
            "ok": True,
            "message": f"Imported {added} contacts from vCard into mock store.",
            "warnings": ["vCard restore adds missing contacts and does not automatically undo edits on conflicting IDs."],
            "count": added,
        }


def resolve_backend(mock_path: str | None = None) -> ContactsBackend:
    env_mock = os.environ.get("CONTACT_CLEANER_MOCK_FILE", "").strip()
    target = mock_path or env_mock
    if target:
        return MockContactsBackend(Path(target).expanduser())
    return AppleContactsBackend()
