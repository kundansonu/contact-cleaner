"""Typed data models for contacts, duplicate candidates, conflicts, and merge plans."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

ConfidenceLevel = Literal["HIGH CONFIDENCE", "MEDIUM CONFIDENCE", "LOW CONFIDENCE"]
AIResult = Literal["true", "false", "uncertain"]


@dataclass
class LabeledValue:
    label: str = ""
    value: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"label": self.label, "value": self.value}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LabeledValue:
        return cls(
            label=str(data.get("label") or ""),
            value=str(data.get("value") or ""),
        )


@dataclass
class PostalAddress:
    label: str = ""
    street: str = ""
    city: str = ""
    state: str = ""
    postal_code: str = ""
    country: str = ""
    iso_country_code: str = ""

    def format_one_line(self) -> str:
        parts = [p.strip() for p in (self.street, self.city, self.state, self.postal_code, self.country) if p and p.strip()]
        return ", ".join(parts).replace("\n", ", ")

    def to_dict(self) -> dict[str, str]:
        return {
            "label": self.label,
            "street": self.street,
            "city": self.city,
            "state": self.state,
            "postal_code": self.postal_code,
            "country": self.country,
            "iso_country_code": self.iso_country_code,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PostalAddress:
        return cls(
            label=str(data.get("label") or ""),
            street=str(data.get("street") or ""),
            city=str(data.get("city") or ""),
            state=str(data.get("state") or ""),
            postal_code=str(data.get("postal_code") or ""),
            country=str(data.get("country") or ""),
            iso_country_code=str(data.get("iso_country_code") or ""),
        )


@dataclass
class SocialProfile:
    label: str = ""
    service: str = ""
    username: str = ""
    url: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "label": self.label,
            "service": self.service,
            "username": self.username,
            "url": self.url,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SocialProfile:
        return cls(
            label=str(data.get("label") or ""),
            service=str(data.get("service") or ""),
            username=str(data.get("username") or ""),
            url=str(data.get("url") or ""),
        )


@dataclass
class Birthday:
    month: int
    day: int
    year: int | None = None

    def format_str(self) -> str:
        if self.year:
            return f"{self.year:04d}-{self.month:02d}-{self.day:02d}"
        return f"--{self.month:02d}-{self.day:02d}"

    def to_dict(self) -> dict[str, int | None]:
        return {"year": self.year, "month": self.month, "day": self.day}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Birthday | None:
        if not data:
            return None
        month = data.get("month")
        day = data.get("day")
        if month is None or day is None:
            return None
        year = data.get("year")
        return cls(
            year=int(year) if year is not None else None,
            month=int(month),
            day=int(day),
        )


@dataclass
class Contact:
    id: str
    first_name: str = ""
    middle_name: str = ""
    last_name: str = ""
    name_prefix: str = ""
    name_suffix: str = ""
    full_name: str = ""
    nickname: str = ""
    company: str = ""
    job_title: str = ""
    department: str = ""
    phones: list[LabeledValue] = field(default_factory=list)
    emails: list[LabeledValue] = field(default_factory=list)
    addresses: list[PostalAddress] = field(default_factory=list)
    birthday: Birthday | None = None
    note: str = ""
    urls: list[LabeledValue] = field(default_factory=list)
    social_profiles: list[SocialProfile] = field(default_factory=list)

    def display_name(self) -> str:
        if self.full_name.strip():
            return self.full_name.strip()
        parts = [p.strip() for p in (self.name_prefix, self.first_name, self.middle_name, self.last_name, self.name_suffix) if p and p.strip()]
        if parts:
            return " ".join(parts)
        if self.nickname.strip():
            return self.nickname.strip()
        if self.company.strip():
            return self.company.strip()
        if self.emails:
            return self.emails[0].value
        if self.phones:
            return self.phones[0].value
        return f"(Unnamed {self.id[:8]})"

    def richness_score(self) -> int:
        score = 0
        for val in (self.first_name, self.middle_name, self.last_name, self.nickname, self.company, self.job_title, self.department, self.note):
            if val.strip():
                score += 1
        score += len(self.phones) * 2
        score += len(self.emails) * 2
        score += len(self.addresses) * 2
        score += len(self.urls)
        score += len(self.social_profiles)
        if self.birthday:
            score += 2
        return score

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "first_name": self.first_name,
            "middle_name": self.middle_name,
            "last_name": self.last_name,
            "name_prefix": self.name_prefix,
            "name_suffix": self.name_suffix,
            "full_name": self.full_name or self.display_name(),
            "nickname": self.nickname,
            "company": self.company,
            "job_title": self.job_title,
            "department": self.department,
            "phones": [p.to_dict() for p in self.phones],
            "emails": [e.to_dict() for e in self.emails],
            "addresses": [a.to_dict() for a in self.addresses],
            "birthday": self.birthday.to_dict() if self.birthday else None,
            "note": self.note,
            "urls": [u.to_dict() for u in self.urls],
            "social_profiles": [s.to_dict() for s in self.social_profiles],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Contact:
        return cls(
            id=str(data.get("id") or ""),
            first_name=str(data.get("first_name") or ""),
            middle_name=str(data.get("middle_name") or ""),
            last_name=str(data.get("last_name") or ""),
            name_prefix=str(data.get("name_prefix") or ""),
            name_suffix=str(data.get("name_suffix") or ""),
            full_name=str(data.get("full_name") or ""),
            nickname=str(data.get("nickname") or ""),
            company=str(data.get("company") or ""),
            job_title=str(data.get("job_title") or ""),
            department=str(data.get("department") or ""),
            phones=[LabeledValue.from_dict(p) for p in (data.get("phones") or [])],
            emails=[LabeledValue.from_dict(e) for e in (data.get("emails") or [])],
            addresses=[PostalAddress.from_dict(a) for a in (data.get("addresses") or [])],
            birthday=Birthday.from_dict(data.get("birthday")),
            note=str(data.get("note") or ""),
            urls=[LabeledValue.from_dict(u) for u in (data.get("urls") or [])],
            social_profiles=[SocialProfile.from_dict(s) for s in (data.get("social_profiles") or [])],
        )


@dataclass
class AIAssessment:
    same_person: bool | str  # True, False, or "uncertain"
    confidence: int  # 0..100
    reason: str
    model: str = ""
    raw_valid: bool = True

    def label(self) -> str:
        if self.same_person is True:
            return "YES"
        if self.same_person is False:
            return "NO"
        return "UNCERTAIN"

    def to_dict(self) -> dict[str, Any]:
        return {
            "same_person": self.same_person,
            "confidence": self.confidence,
            "reason": self.reason,
            "model": self.model,
            "raw_valid": self.raw_valid,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> AIAssessment | None:
        if not data:
            return None
        sp = data.get("same_person")
        if sp not in (True, False, "uncertain"):
            sp = "uncertain"
        return cls(
            same_person=sp,
            confidence=int(data.get("confidence", 0)),
            reason=str(data.get("reason") or ""),
            model=str(data.get("model") or ""),
            raw_valid=bool(data.get("raw_valid", True)),
        )


@dataclass
class DuplicatePair:
    pair_id: str
    contact_a: Contact
    contact_b: Contact
    score: int
    confidence_level: ConfidenceLevel
    match_type: str  # "deterministic" | "fuzzy" | "ai-assisted"
    shared_phones: list[str] = field(default_factory=list)
    shared_emails: list[str] = field(default_factory=list)
    name_similarity: float = 0.0
    company_match: bool = False
    reasons: list[str] = field(default_factory=list)
    score_breakdown: dict[str, int] = field(default_factory=dict)
    ai_assessment: AIAssessment | None = None
    recommended_action: str = "review"
    status: str = "pending"  # pending | approved_keep_a | approved_keep_b | skipped | rejected | merged

    def to_dict(self) -> dict[str, Any]:
        return {
            "pair_id": self.pair_id,
            "contact_a": self.contact_a.to_dict(),
            "contact_b": self.contact_b.to_dict(),
            "score": self.score,
            "confidence_level": self.confidence_level,
            "match_type": self.match_type,
            "shared_phones": self.shared_phones,
            "shared_emails": self.shared_emails,
            "name_similarity": round(self.name_similarity, 4),
            "company_match": self.company_match,
            "reasons": self.reasons,
            "score_breakdown": self.score_breakdown,
            "ai_assessment": self.ai_assessment.to_dict() if self.ai_assessment else None,
            "recommended_action": self.recommended_action,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DuplicatePair:
        return cls(
            pair_id=str(data["pair_id"]),
            contact_a=Contact.from_dict(data["contact_a"]),
            contact_b=Contact.from_dict(data["contact_b"]),
            score=int(data["score"]),
            confidence_level=data["confidence_level"],
            match_type=str(data["match_type"]),
            shared_phones=list(data.get("shared_phones") or []),
            shared_emails=list(data.get("shared_emails") or []),
            name_similarity=float(data.get("name_similarity", 0.0)),
            company_match=bool(data.get("company_match", False)),
            reasons=list(data.get("reasons") or []),
            score_breakdown=dict(data.get("score_breakdown") or {}),
            ai_assessment=AIAssessment.from_dict(data.get("ai_assessment")),
            recommended_action=str(data.get("recommended_action") or "review"),
            status=str(data.get("status") or "pending"),
        )


@dataclass
class FieldConflict:
    field_name: str
    display_label: str
    value_a: str
    value_b: str
    raw_a: Any
    raw_b: Any


@dataclass
class MergePlan:
    keep_contact: Contact
    remove_contact: Contact
    merged_contact: Contact
    added_items: list[str] = field(default_factory=list)
    conflicts: list[FieldConflict] = field(default_factory=list)
    notes_merged: bool = False
