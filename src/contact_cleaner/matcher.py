"""Multi-stage duplicate detection with blocking/indexing and explainable scoring."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable

from .models import ConfidenceLevel, Contact, DuplicatePair
from .normalize import (
    NormalizedPhone,
    compact_name,
    email_domain,
    is_freemail_domain,
    name_similarity,
    normalize_address,
    normalize_company,
    normalize_email,
    normalize_name,
    normalize_phone,
    normalize_url,
    phones_match,
    phonetic_key,
)

ProgressCallback = Callable[[int, int, str], None]


@dataclass
class _IndexedContact:
    contact: Contact
    display_name: str
    norm_name: str
    clean_name: str
    compact_name: str
    phonetic: str
    norm_company: str
    norm_job: str
    phones: list[NormalizedPhone]
    emails: set[str]
    corp_domains: set[str]
    addresses: set[str]
    urls: set[str]
    nickname: str


def _make_pair_id(id_a: str, id_b: str) -> str:
    lo, hi = (id_a, id_b) if id_a <= id_b else (id_b, id_a)
    digest = hashlib.sha256(f"{lo}::{hi}".encode("utf-8")).hexdigest()
    return digest[:16]


def _index_contact(contact: Contact, default_region: str) -> _IndexedContact:
    disp = contact.display_name()
    phones: list[NormalizedPhone] = []
    for p in contact.phones:
        np = normalize_phone(p.value, default_region=default_region)
        if np is not None:
            phones.append(np)

    emails: set[str] = set()
    corp_domains: set[str] = set()
    for e in contact.emails:
        ne = normalize_email(e.value)
        if ne:
            emails.add(ne)
            dom = email_domain(ne)
            if dom and not is_freemail_domain(dom):
                corp_domains.add(dom)

    addresses = {na for a in contact.addresses if (na := normalize_address(a)) and len(na) >= 8}
    urls = {nu for u in contact.urls if (nu := normalize_url(u.value))}

    return _IndexedContact(
        contact=contact,
        display_name=disp,
        norm_name=normalize_name(disp, strip_noise=False),
        clean_name=normalize_name(disp, strip_noise=True),
        compact_name=compact_name(disp),
        phonetic=phonetic_key(disp),
        norm_company=normalize_company(contact.company),
        norm_job=normalize_name(contact.job_title, strip_noise=False),
        phones=phones,
        emails=emails,
        corp_domains=corp_domains,
        addresses=addresses,
        urls=urls,
        nickname=normalize_name(contact.nickname, strip_noise=False),
    )


def _generate_candidate_pairs(
    indexed: list[_IndexedContact],
    max_block_size: int = 200,
    progress_cb: ProgressCallback | None = None,
) -> set[tuple[int, int]]:
    """Build blocking indexes so we avoid O(n^2) comparisons across thousands of contacts."""
    blocks: dict[str, list[int]] = defaultdict(list)
    total = len(indexed)

    for idx, item in enumerate(indexed):
        for phone in item.phones:
            if phone.is_valid_length:
                blocks[f"ph:{phone.canonical}"].append(idx)
                if len(phone.national_digits) >= 7:
                    blocks[f"phn:{phone.national_digits}"].append(idx)

        for email in item.emails:
            blocks[f"em:{email}"].append(idx)

        if item.clean_name:
            if len(item.clean_name) >= 3:
                blocks[f"np:{item.compact_name[:4]}"].append(idx)
            tokens = item.clean_name.split()
            if tokens and len(tokens[0]) >= 3:
                blocks[f"nt1:{tokens[0][:4]}"].append(idx)
            if len(tokens) >= 2 and len(tokens[-1]) >= 3:
                blocks[f"ntL:{tokens[-1][:4]}"].append(idx)

        if item.phonetic:
            # First-token phonetic + last-token phonetic for typo tolerance
            ph_parts = item.phonetic.split("-")
            if ph_parts[0]:
                blocks[f"phk1:{ph_parts[0]}"].append(idx)
            if len(ph_parts) >= 2 and ph_parts[-1]:
                blocks[f"phkL:{ph_parts[-1]}"].append(idx)

        if item.norm_company and len(item.norm_company) >= 3:
            blocks[f"co:{item.norm_company}"].append(idx)

        for dom in item.corp_domains:
            blocks[f"dom:{dom}"].append(idx)

        if item.contact.birthday:
            b = item.contact.birthday
            blocks[f"bd:{b.month:02d}-{b.day:02d}"].append(idx)

        if progress_cb and (idx % 200 == 0 or idx == total - 1):
            progress_cb(idx + 1, total, "Indexing")

    candidates: set[tuple[int, int]] = set()
    # Deterministic strong keys (phone/email) always emit pairs even if block is large
    for key, members in blocks.items():
        if len(members) < 2:
            continue
        is_strong = key.startswith(("ph:", "phn:", "em:"))
        if not is_strong and len(members) > max_block_size:
            continue
        # Deduplicate while preserving index order
        unique = sorted(set(members))
        for i in range(len(unique)):
            a = unique[i]
            for j in range(i + 1, len(unique)):
                candidates.add((a, unique[j]))

    return candidates


def classify_confidence(score: int) -> ConfidenceLevel:
    if score >= 80:
        return "HIGH CONFIDENCE"
    if score >= 50:
        return "MEDIUM CONFIDENCE"
    return "LOW CONFIDENCE"


def score_pair(item_a: _IndexedContact, item_b: _IndexedContact) -> DuplicatePair | None:
    """Compute explainable duplicate score and metadata for a single pair."""
    breakdown: dict[str, int] = {}
    reasons: list[str] = []
    shared_phones: list[str] = []
    shared_emails: list[str] = []
    possible_phone_match = False

    # 1. Phone comparison
    seen_shared_phones: set[str] = set()
    exact_phone_found = False
    for pa in item_a.phones:
        for pb in item_b.phones:
            result = phones_match(pa, pb)
            if result == "exact":
                exact_phone_found = True
                if pa.canonical not in seen_shared_phones:
                    seen_shared_phones.add(pa.canonical)
                    shared_phones.append(pa.canonical)
            elif result == "possible":
                possible_phone_match = True
                label = pa.canonical if pa.has_explicit_country else pb.canonical
                if label not in seen_shared_phones:
                    seen_shared_phones.add(label)
                    shared_phones.append(label)

    if exact_phone_found:
        breakdown["same_phone"] = 60
        reasons.append(f"Same normalized phone ({', '.join(shared_phones[:2])})")
    elif possible_phone_match:
        breakdown["possible_phone"] = 45
        reasons.append(f"Matching phone digits with missing country code ({', '.join(shared_phones[:2])})")

    # 2. Email comparison
    common_emails = sorted(item_a.emails & item_b.emails)
    if common_emails:
        shared_emails.extend(common_emails)
        breakdown["same_email"] = 60
        reasons.append(f"Same email ({', '.join(common_emails[:2])})")

    # 3. Name similarity
    sim = name_similarity(item_a.display_name, item_b.display_name)
    # Check nickname match against other contact's name
    nick_match = False
    if item_a.nickname and item_b.clean_name and (item_a.nickname == item_b.clean_name or item_a.nickname in item_b.clean_name.split()):
        nick_match = True
    elif item_b.nickname and item_a.clean_name and (item_b.nickname == item_a.clean_name or item_b.nickname in item_a.clean_name.split()):
        nick_match = True

    if item_a.norm_name and item_b.norm_name and item_a.norm_name == item_b.norm_name:
        breakdown["same_name"] = 30
        reasons.append("Exact normalized name match")
    elif sim >= 0.90:
        breakdown["very_similar_name"] = 25
        reasons.append(f"Very similar name ({int(round(sim * 100))}%)")
    elif sim >= 0.80:
        breakdown["similar_name"] = 18
        reasons.append(f"Similar name ({int(round(sim * 100))}%)")
    elif sim >= 0.70:
        breakdown["moderate_name"] = 12
        reasons.append(f"Moderately similar name ({int(round(sim * 100))}%)")
    elif nick_match:
        breakdown["nickname_match"] = 10
        reasons.append("Nickname matches name")

    # 4. Supporting fields
    company_match = False
    if item_a.norm_company and item_b.norm_company:
        if item_a.norm_company == item_b.norm_company:
            company_match = True
            breakdown["same_company"] = 10
            reasons.append("Same company")
        elif SequenceMatcher_ratio_quick(item_a.norm_company, item_b.norm_company) >= 0.88:
            company_match = True
            breakdown["similar_company"] = 8
            reasons.append("Similar company")

    if item_a.norm_job and item_b.norm_job and item_a.norm_job == item_b.norm_job:
        breakdown["same_job_title"] = 5
        reasons.append("Same job title")

    if item_a.addresses & item_b.addresses:
        breakdown["same_address"] = 10
        reasons.append("Same postal address")

    if item_a.urls & item_b.urls:
        breakdown["same_url"] = 8
        reasons.append("Same URL")

    if item_a.contact.birthday and item_b.contact.birthday:
        ba, bb = item_a.contact.birthday, item_b.contact.birthday
        if ba.month == bb.month and ba.day == bb.day:
            if ba.year and bb.year and ba.year == bb.year:
                breakdown["same_birthday"] = 15
                reasons.append("Same birthday (full date)")
            elif not ba.year or not bb.year:
                breakdown["same_birthday_md"] = 8
                reasons.append("Same birthday (month & day)")

    # Corporate email domain hint when names are also somewhat similar
    if not common_emails and (item_a.corp_domains & item_b.corp_domains) and sim >= 0.65:
        breakdown["shared_corp_domain"] = 5
        reasons.append("Same corporate email domain")

    raw_score = sum(breakdown.values())
    # Never inflate name-only matches into HIGH CONFIDENCE — require explicit review!
    has_strong_id = exact_phone_found or bool(common_emails)
    if not has_strong_id and not possible_phone_match:
        score = min(raw_score, 65)
    else:
        score = min(raw_score, 100)

    if score <= 0:
        return None

    match_type = "deterministic" if (exact_phone_found or bool(common_emails)) else "fuzzy"
    confidence_level = classify_confidence(score)

    # Conservative recommendation: never suggest auto-merge for fuzzy-only or conflicting-name pairs
    if confidence_level == "HIGH CONFIDENCE" and has_strong_id:
        recommended = "merge_candidate"
    elif confidence_level == "MEDIUM CONFIDENCE":
        recommended = "review_carefully"
    else:
        recommended = "manual_check"

    # Order contacts deterministically (richer contact as A by default)
    ca, cb = item_a.contact, item_b.contact
    if cb.richness_score() > ca.richness_score():
        ca, cb = cb, ca

    return DuplicatePair(
        pair_id=_make_pair_id(ca.id, cb.id),
        contact_a=ca,
        contact_b=cb,
        score=score,
        confidence_level=confidence_level,
        match_type=match_type,
        shared_phones=shared_phones,
        shared_emails=shared_emails,
        name_similarity=sim,
        company_match=company_match,
        reasons=reasons,
        score_breakdown=breakdown,
        recommended_action=recommended,
    )


def SequenceMatcher_ratio_quick(a: str, b: str) -> float:
    from difflib import SequenceMatcher

    return SequenceMatcher(None, a, b).ratio()


def is_ambiguous_pair(pair: DuplicatePair, min_score: int = 30, max_score: int = 89) -> bool:
    """Determine whether a candidate pair should be sent to local Ollama for a second opinion."""
    if pair.score < min_score:
        return False
    if pair.score <= max_score:
        return True
    # Also send high-score pairs if names differ sharply (possible shared office/family phone!)
    if pair.name_similarity < 0.65 and pair.contact_a.display_name() and pair.contact_b.display_name():
        return True
    return False


def find_duplicate_pairs(
    contacts: list[Contact],
    default_region: str = "US",
    min_report_score: int = 30,
    max_block_size: int = 200,
    progress_cb: ProgressCallback | None = None,
) -> list[DuplicatePair]:
    """Find and rank duplicate candidate pairs across a contact list."""
    if len(contacts) < 2:
        return []

    indexed = [_index_contact(c, default_region=default_region) for c in contacts]
    candidate_indices = _generate_candidate_pairs(
        indexed,
        max_block_size=max_block_size,
        progress_cb=progress_cb,
    )

    pairs: list[DuplicatePair] = []
    total_candidates = len(candidate_indices)
    for pos, (i, j) in enumerate(sorted(candidate_indices)):
        pair = score_pair(indexed[i], indexed[j])
        if pair is not None and pair.score >= min_report_score:
            pairs.append(pair)
        if progress_cb and (pos % 200 == 0 or pos == total_candidates - 1):
            progress_cb(pos + 1, max(total_candidates, 1), "Scoring")

    pairs.sort(key=lambda p: (-p.score, -p.name_similarity, p.contact_a.display_name().lower()))
    return pairs
