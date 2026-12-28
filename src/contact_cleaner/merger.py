"""Conservative, lossless contact merge planner and conflict resolver."""

from __future__ import annotations

from typing import Literal

from .models import (
    Birthday,
    Contact,
    FieldConflict,
    LabeledValue,
    MergePlan,
    PostalAddress,
    SocialProfile,
)
from .normalize import (
    normalize_address,
    normalize_email,
    normalize_phone,
    normalize_url,
    phones_match,
)


def _merge_phones(
    keep_phones: list[LabeledValue],
    remove_phones: list[LabeledValue],
    default_region: str,
) -> tuple[list[LabeledValue], list[str]]:
    merged = [LabeledValue(label=p.label, value=p.value) for p in keep_phones]
    norm_existing = [normalize_phone(p.value, default_region=default_region) for p in merged]
    added: list[str] = []

    for candidate in remove_phones:
        nc = normalize_phone(candidate.value, default_region=default_region)
        matched_idx: int | None = None
        for idx, ne in enumerate(norm_existing):
            if nc and ne and phones_match(ne, nc) == "exact":
                matched_idx = idx
                break
            if candidate.value.strip() == merged[idx].value.strip():
                matched_idx = idx
                break
        if matched_idx is None:
            merged.append(LabeledValue(label=candidate.label, value=candidate.value))
            norm_existing.append(nc)
            label_part = f" ({candidate.label})" if candidate.label else ""
            added.append(f"Phone: {candidate.value}{label_part}")
        else:
            # Preserve label if surviving record had none
            if not merged[matched_idx].label and candidate.label:
                merged[matched_idx].label = candidate.label
    return merged, added


def _merge_emails(
    keep_emails: list[LabeledValue],
    remove_emails: list[LabeledValue],
) -> tuple[list[LabeledValue], list[str]]:
    merged = [LabeledValue(label=e.label, value=e.value) for e in keep_emails]
    seen: dict[str, int] = {}
    for idx, e in enumerate(merged):
        key = normalize_email(e.value) or e.value.strip().lower()
        seen[key] = idx
    added: list[str] = []

    for candidate in remove_emails:
        key = normalize_email(candidate.value) or candidate.value.strip().lower()
        if not key:
            continue
        if key not in seen:
            seen[key] = len(merged)
            merged.append(LabeledValue(label=candidate.label, value=candidate.value))
            label_part = f" ({candidate.label})" if candidate.label else ""
            added.append(f"Email: {candidate.value}{label_part}")
        else:
            idx = seen[key]
            if not merged[idx].label and candidate.label:
                merged[idx].label = candidate.label
    return merged, added


def _merge_addresses(
    keep_addrs: list[PostalAddress],
    remove_addrs: list[PostalAddress],
) -> tuple[list[PostalAddress], list[str]]:
    merged = [PostalAddress.from_dict(a.to_dict()) for a in keep_addrs]
    seen: dict[str, int] = {}
    for idx, a in enumerate(merged):
        key = normalize_address(a)
        if key:
            seen[key] = idx
    added: list[str] = []

    for candidate in remove_addrs:
        key = normalize_address(candidate)
        if not key:
            continue
        if key not in seen:
            seen[key] = len(merged)
            merged.append(PostalAddress.from_dict(candidate.to_dict()))
            added.append(f"Address: {candidate.format_one_line()}")
        else:
            idx = seen[key]
            if not merged[idx].label and candidate.label:
                merged[idx].label = candidate.label
    return merged, added


def _merge_urls(
    keep_urls: list[LabeledValue],
    remove_urls: list[LabeledValue],
) -> tuple[list[LabeledValue], list[str]]:
    merged = [LabeledValue(label=u.label, value=u.value) for u in keep_urls]
    seen: dict[str, int] = {}
    for idx, u in enumerate(merged):
        key = normalize_url(u.value) or u.value.strip().lower()
        seen[key] = idx
    added: list[str] = []

    for candidate in remove_urls:
        key = normalize_url(candidate.value) or candidate.value.strip().lower()
        if not key:
            continue
        if key not in seen:
            seen[key] = len(merged)
            merged.append(LabeledValue(label=candidate.label, value=candidate.value))
            added.append(f"URL: {candidate.value}")
        else:
            idx = seen[key]
            if not merged[idx].label and candidate.label:
                merged[idx].label = candidate.label
    return merged, added


def _merge_social_profiles(
    keep_sp: list[SocialProfile],
    remove_sp: list[SocialProfile],
) -> tuple[list[SocialProfile], list[str]]:
    merged = [SocialProfile.from_dict(s.to_dict()) for s in keep_sp]
    seen: set[tuple[str, str, str]] = {
        (s.service.lower(), s.username.lower(), normalize_url(s.url)) for s in merged
    }
    added: list[str] = []
    for candidate in remove_sp:
        key = (candidate.service.lower(), candidate.username.lower(), normalize_url(candidate.url))
        if key not in seen:
            seen.add(key)
            merged.append(SocialProfile.from_dict(candidate.to_dict()))
            desc = candidate.username or candidate.url
            added.append(f"Social ({candidate.service or 'profile'}): {desc}")
    return merged, added


def _single_field_merge(
    keep_val: str,
    remove_val: str,
    field_name: str,
    display_label: str,
    conflicts: list[FieldConflict],
    added: list[str],
    detect_conflict: bool = True,
) -> str:
    kv = keep_val.strip()
    rv = remove_val.strip()
    if not kv and rv:
        added.append(f"{display_label}: {rv}")
        return rv
    if kv and rv and kv.lower() != rv.lower() and detect_conflict:
        conflicts.append(
            FieldConflict(
                field_name=field_name,
                display_label=display_label,
                value_a=kv,
                value_b=rv,
                raw_a=kv,
                raw_b=rv,
            )
        )
    return kv


def plan_merge(
    contact_a: Contact,
    contact_b: Contact,
    keep: Literal["a", "b"] = "a",
    default_region: str = "US",
) -> MergePlan:
    """Build a lossless merge plan without modifying either input contact."""
    if keep == "a":
        survivor, donor = contact_a, contact_b
    else:
        survivor, donor = contact_b, contact_a

    merged = Contact.from_dict(survivor.to_dict())
    added: list[str] = []
    conflicts: list[FieldConflict] = []

    # Multi-value fields: preserve all unique entries and labels
    merged.phones, added_p = _merge_phones(survivor.phones, donor.phones, default_region=default_region)
    merged.emails, added_e = _merge_emails(survivor.emails, donor.emails)
    merged.addresses, added_a = _merge_addresses(survivor.addresses, donor.addresses)
    merged.urls, added_u = _merge_urls(survivor.urls, donor.urls)
    merged.social_profiles, added_s = _merge_social_profiles(survivor.social_profiles, donor.social_profiles)
    added.extend(added_p + added_e + added_a + added_u + added_s)

    # Single-value descriptive fields: fill missing, surface conflicts explicitly
    merged.first_name = _single_field_merge(
        survivor.first_name, donor.first_name, "first_name", "First name", conflicts, added
    )
    merged.middle_name = _single_field_merge(
        survivor.middle_name, donor.middle_name, "middle_name", "Middle name", conflicts, added
    )
    merged.last_name = _single_field_merge(
        survivor.last_name, donor.last_name, "last_name", "Last name", conflicts, added
    )
    merged.name_prefix = _single_field_merge(
        survivor.name_prefix, donor.name_prefix, "name_prefix", "Prefix", conflicts, added
    )
    merged.name_suffix = _single_field_merge(
        survivor.name_suffix, donor.name_suffix, "name_suffix", "Suffix", conflicts, added
    )
    merged.nickname = _single_field_merge(
        survivor.nickname, donor.nickname, "nickname", "Nickname", conflicts, added
    )
    merged.company = _single_field_merge(
        survivor.company, donor.company, "company", "Company", conflicts, added
    )
    merged.job_title = _single_field_merge(
        survivor.job_title, donor.job_title, "job_title", "Job title", conflicts, added
    )
    merged.department = _single_field_merge(
        survivor.department, donor.department, "department", "Department", conflicts, added
    )

    # Update formatted full_name if missing parts were added
    name_parts = [p.strip() for p in (merged.name_prefix, merged.first_name, merged.middle_name, merged.last_name, merged.name_suffix) if p and p.strip()]
    if name_parts:
        merged.full_name = " ".join(name_parts)

    # Birthday
    if survivor.birthday is None and donor.birthday is not None:
        merged.birthday = Birthday.from_dict(donor.birthday.to_dict())
        added.append(f"Birthday: {merged.birthday.format_str()}")
    elif survivor.birthday is not None and donor.birthday is not None:
        sb, db = survivor.birthday, donor.birthday
        if sb.month == db.month and sb.day == db.day:
            if sb.year is None and db.year is not None:
                merged.birthday = Birthday(year=db.year, month=sb.month, day=sb.day)
                added.append(f"Birthday year: {db.year}")
            elif sb.year is not None and db.year is not None and sb.year != db.year:
                conflicts.append(
                    FieldConflict(
                        field_name="birthday",
                        display_label="Birthday",
                        value_a=sb.format_str(),
                        value_b=db.format_str(),
                        raw_a=sb,
                        raw_b=db,
                    )
                )
        else:
            conflicts.append(
                FieldConflict(
                    field_name="birthday",
                    display_label="Birthday",
                    value_a=sb.format_str(),
                    value_b=db.format_str(),
                    raw_a=sb,
                    raw_b=db,
                )
            )

    # Notes: never drop either note silently
    sn = survivor.note.strip()
    dn = donor.note.strip()
    notes_merged = False
    if not sn and dn:
        merged.note = dn
        added.append("Note: copied from duplicate record")
    elif sn and dn and sn != dn:
        merged.note = f"{sn}\n\n--- Merged from {donor.display_name()} ---\n{dn}"
        notes_merged = True
        added.append("Note: combined unique notes from both records")

    return MergePlan(
        keep_contact=survivor,
        remove_contact=donor,
        merged_contact=merged,
        added_items=added,
        conflicts=conflicts,
        notes_merged=notes_merged,
    )


def apply_conflict_choice(plan: MergePlan, conflict: FieldConflict, choice: Literal["a", "b", "skip"]) -> None:
    """Apply the user's conflict choice to the merged contact in-place."""
    if choice == "a" or choice == "skip":
        # Survivor value is already kept on merged_contact
        return
    if choice == "b":
        setattr(plan.merged_contact, conflict.field_name, conflict.raw_b)
        if conflict.field_name in ("first_name", "middle_name", "last_name", "name_prefix", "name_suffix"):
            parts = [
                p.strip()
                for p in (
                    plan.merged_contact.name_prefix,
                    plan.merged_contact.first_name,
                    plan.merged_contact.middle_name,
                    plan.merged_contact.last_name,
                    plan.merged_contact.name_suffix,
                )
                if p and p.strip()
            ]
            if parts:
                plan.merged_contact.full_name = " ".join(parts)
