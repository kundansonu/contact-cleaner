"""Command-line interface for contact-cleaner."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from . import __version__
from .ai_providers import create_ai_client, find_api_key, is_cloud_provider
from .backend import ContactsBackendError, resolve_backend
from .backup import create_backup, list_backups, restore_backup, verify_backup_integrity
from .config import (
    PROVIDER_API_KEY_ENVS,
    SUPPORTED_AI_PROVIDERS,
    AppConfig,
    PrivacyError,
    detect_default_region,
    load_config,
    save_config,
    validate_localhost_endpoint,
)
from .matcher import find_duplicate_pairs, is_ambiguous_pair
from .merger import apply_conflict_choice, plan_merge
from .models import Contact, DuplicatePair
from .normalize import HAS_PHONENUMBERS
from .ollama_client import OllamaError, list_models_cli
from .reports import load_report, write_reports
from .storage import (
    APP_DIR,
    BACKUPS_DIR,
    CONFIG_PATH,
    REPORT_CSV_PATH,
    REPORT_JSON_PATH,
    STATE_PATH,
    ensure_app_dirs,
    load_review_state,
    save_review_state,
    write_json_secure,
)

SEP = "=" * 60
SUBSEP = "-" * 60


def _progress_bar(current: int, total: int, label: str = "Scanning", width: int = 24) -> None:
    if not sys.stderr.isatty() or total <= 0:
        return
    ratio = min(max(current / total, 0.0), 1.0)
    filled = int(round(ratio * width))
    bar = "█" * filled + "░" * (width - filled)
    pct = int(round(ratio * 100))
    sys.stderr.write(f"\r{label}... [{bar}] {pct:3d}%")
    if current >= total:
        sys.stderr.write("\n")
    sys.stderr.flush()


def _prompt(text: str) -> str:
    try:
        return input(text).strip()
    except (EOFError, KeyboardInterrupt):
        print("\nAborted by user.")
        return "q"


def _confirm_yes(text: str) -> bool:
    ans = _prompt(text).lower()
    return ans == "y"


def _format_contact_summary(title: str, contact: Contact, verbose: bool = False) -> str:
    lines = [title, "-" * len(title)]
    lines.append(f"Name: {contact.display_name()}")
    if verbose:
        lines.append(f"ID: {contact.id}")
        if contact.nickname:
            lines.append(f"Nickname: {contact.nickname}")
    if contact.phones:
        for p in contact.phones:
            lbl = f" ({p.label})" if p.label else ""
            lines.append(f"Phone: {p.value}{lbl}")
    else:
        lines.append("Phone:")
    if contact.emails:
        for e in contact.emails:
            lbl = f" ({e.label})" if e.label else ""
            lines.append(f"Email: {e.value}{lbl}")
    else:
        lines.append("Email:")
    if contact.company or verbose:
        lines.append(f"Company: {contact.company}")
    if verbose:
        if contact.job_title:
            lines.append(f"Job title: {contact.job_title}")
        if contact.department:
            lines.append(f"Department: {contact.department}")
    if contact.addresses and (verbose or len(contact.addresses) <= 2):
        for a in contact.addresses:
            lbl = f" ({a.label})" if a.label else ""
            lines.append(f"Address: {a.format_one_line()}{lbl}")
    if verbose:
        if contact.birthday:
            lines.append(f"Birthday: {contact.birthday.format_str()}")
        for u in contact.urls:
            lines.append(f"URL: {u.value}")
        for sp in contact.social_profiles:
            lines.append(f"Social ({sp.service}): {sp.username or sp.url}")
        if contact.note:
            preview = contact.note.replace("\n", " | ")
            if len(preview) > 200:
                preview = preview[:197] + "..."
            lines.append(f"Notes: {preview}")
    return "\n".join(lines)


def _print_pair(pair: DuplicatePair, index: int, total: int, verbose: bool = False) -> None:
    conf_word = pair.confidence_level.replace(" CONFIDENCE", "")
    print(f"\n{SEP}\n")
    print(f"Possible duplicate {index} / {total}")
    print(f"Pair ID: {pair.pair_id}")
    print(f"Confidence: {conf_word} ({pair.score}%) [{pair.match_type}]")
    if pair.reasons:
        print("Signals: " + "; ".join(pair.reasons))
    print()
    print(_format_contact_summary("Contact A", pair.contact_a, verbose=verbose))
    print()
    print(_format_contact_summary("Contact B", pair.contact_b, verbose=verbose))
    if pair.ai_assessment:
        ai = pair.ai_assessment
        print()
        if ":" in ai.model and ai.model.split(":", 1)[0] in ("gemini", "openai", "anthropic", "openai-compatible"):
            print(f"AI assessment ({ai.model}):")
        else:
            print("Ollama assessment:")
        print(f"Same person: {ai.label()}")
        print(f"Confidence: {ai.confidence}%")
        print("Reason:")
        print(ai.reason)
    print(f"\n{SUBSEP}\n")


def _print_backend_error(exc: ContactsBackendError) -> None:
    print(f"Error: {exc}", file=sys.stderr)
    if exc.hint:
        print(f"\n{exc.hint}", file=sys.stderr)


# MARK: - Subcommands

def cmd_scan(args: argparse.Namespace) -> int:
    cfg = load_config()
    region = (args.default_region or cfg.resolved_region()).upper()

    try:
        backend = resolve_backend(args.mock)
    except Exception as exc:
        print(f"Error initializing backend: {exc}", file=sys.stderr)
        return 1

    print("Scanning Apple Contacts..." if backend.name == "apple-contacts" else "Scanning mock Contacts...")
    try:
        fetch = backend.fetch_all()
    except ContactsBackendError as exc:
        _print_backend_error(exc)
        return 1

    for warn in fetch.warnings:
        print(f"Note: {warn}")

    total_contacts = len(fetch.contacts)
    print(f"Scanning {total_contacts:,} contacts...")

    pairs = find_duplicate_pairs(
        fetch.contacts,
        default_region=region,
        min_report_score=cfg.min_report_score,
        max_block_size=cfg.max_block_size,
        progress_cb=_progress_bar if total_contacts >= 50 else None,
    )

    # Preserve existing review decisions if pair IDs still match
    state = load_review_state()
    decisions = state.get("decisions", {})
    for pair in pairs:
        saved = decisions.get(pair.pair_id)
        if isinstance(saved, dict) and saved.get("status"):
            pair.status = str(saved["status"])

    # Decide whether to run local Ollama for ambiguous matches
    if args.no_ai:
        use_ai = False
        explicit_ai = False
    elif args.ai:
        use_ai = True
        explicit_ai = True
    else:
        use_ai = cfg.ai_enabled_by_default
        explicit_ai = False

    ai_provider = cfg.resolved_provider(args.provider)
    ai_model = ""
    ai_evaluated = 0
    if use_ai:
        ambiguous = [
            p for p in pairs
            if is_ambiguous_pair(p, min_score=cfg.ambiguous_min_score, max_score=cfg.ambiguous_max_score)
        ]
        if ambiguous:
            try:
                endpoint = cfg.resolved_endpoint(args.endpoint, provider=ai_provider)
                model = cfg.resolved_model(args.model, provider=ai_provider)
                cloud = is_cloud_provider(ai_provider, endpoint)
                client = create_ai_client(
                    provider=ai_provider,
                    model=model,
                    endpoint=endpoint,
                    timeout_seconds=cfg.ollama_timeout_seconds,
                )
                ai_model = client.resolve_and_verify_model()

                proceed_ai = True
                if cloud and not args.yes_cloud:
                    print()
                    print(f"WARNING: Online AI provider '{ai_provider}' (model: {ai_model}) selected.")
                    print(
                        f"Minimal contact fields (name, company, phones, emails, addresses, job title, birthday)\n"
                        f"for {len(ambiguous)} ambiguous pair(s) will be sent to {ai_provider}.\n"
                        f"Contact IDs and notes are NOT sent."
                    )
                    proceed_ai = _confirm_yes(f"Send {len(ambiguous)} ambiguous pair(s) to {ai_provider}? [y/N] ")
                    if not proceed_ai:
                        print("Skipped online AI evaluation. Continuing with deterministic + fuzzy results only.")
                        ai_model = ""

                if proceed_ai:
                    label = f"online {ai_provider}" if cloud else "local Ollama"
                    print(f"Running {label} ({ai_model}) on {len(ambiguous)} ambiguous pair(s)...")
                    for idx, pair in enumerate(ambiguous, start=1):
                        try:
                            assessment = client.evaluate_pair(pair.contact_a, pair.contact_b)
                            pair.ai_assessment = assessment
                            if pair.match_type != "deterministic":
                                pair.match_type = "ai-assisted"
                            ai_evaluated += 1
                        except OllamaError as exc:
                            print(f"\nWarning: AI evaluation stopped early: {exc}", file=sys.stderr)
                            break
                        _progress_bar(idx, len(ambiguous), "AI review")
            except (PrivacyError, OllamaError, ValueError) as exc:
                if explicit_ai:
                    print(f"Error: {exc}", file=sys.stderr)
                    return 1
                print(f"Note: Skipping AI step ({exc})")
                print("Continuing with deterministic + fuzzy results only.")

    out_json, out_csv = write_reports(
        pairs=pairs,
        total_contacts=total_contacts,
        backend_name=backend.name,
        icloud_likely=fetch.icloud_likely,
        notes_accessible=fetch.notes_accessible,
        ai_enabled=use_ai and bool(ai_model),
        ai_provider=ai_provider,
        ai_model=ai_model,
        default_region=region,
        warnings=fetch.warnings,
    )

    det_count = sum(1 for p in pairs if p.match_type == "deterministic")
    print()
    print(f"Contacts found: {total_contacts:,}")
    print()
    print(f"Deterministic matches: {det_count}")
    print(f"AI-assisted matches: {ai_evaluated}")
    print(f"Total possible duplicates: {len(pairs)}")
    print()
    print("Report:")
    print(out_json)
    print(out_csv)
    if fetch.icloud_likely:
        print()
        print("Note: iCloud/CardDAV contacts detected. Any future merges may sync across your Apple devices.")
    if pairs:
        print()
        print("Next step: run `contact-cleaner review` to inspect matches (nothing has been modified).")
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    try:
        report, pairs = load_report()
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    state = load_review_state()
    decisions: dict[str, Any] = state.setdefault("decisions", {})

    level_order = {"low": 0, "medium": 50, "high": 80}
    min_score = level_order.get(args.min_confidence, 0)

    filtered: list[DuplicatePair] = []
    for p in pairs:
        saved = decisions.get(p.pair_id)
        if isinstance(saved, dict) and saved.get("status"):
            p.status = str(saved["status"])
        if p.score < min_score:
            continue
        if not args.include_resolved and p.status != "pending":
            continue
        filtered.append(p)

    if not filtered:
        print("No pending duplicate pairs to review.")
        if pairs:
            approved = sum(1 for p in pairs if decisions.get(p.pair_id, {}).get("status") in ("approved_keep_a", "approved_keep_b"))
            if approved:
                print(f"You have {approved} approved merge(s) queued. Run `contact-cleaner merge` to apply them safely.")
        return 0

    total = len(pairs)
    reviewed_this_session = 0
    approved_this_session = 0
    print(f"Resuming review ({len(filtered)} pending out of {total} total pairs).")
    print("Nothing will be modified during review. Choices are saved for `contact-cleaner merge`.")

    idx_in_list = 0
    while idx_in_list < len(filtered):
        pair = filtered[idx_in_list]
        display_num = next((i + 1 for i, p in enumerate(pairs) if p.pair_id == pair.pair_id), idx_in_list + 1)
        _print_pair(pair, display_num, total, verbose=False)

        while True:
            print("[A] Keep Contact A")
            print("[B] Keep Contact B")
            print("[S] Skip")
            print("[R] Reject (not a duplicate)")
            print("[V] View full details")
            print("[M] Manually select merge target")
            print("[Q] Quit")
            print()
            choice = _prompt("Choice: ").lower()

            if choice == "v":
                _print_pair(pair, display_num, total, verbose=True)
                continue
            if choice == "a":
                decisions[pair.pair_id] = {"status": "approved_keep_a", "keep": "a"}
                save_review_state(state)
                reviewed_this_session += 1
                approved_this_session += 1
                print(f"Queued merge: keep '{pair.contact_a.display_name()}', remove '{pair.contact_b.display_name()}'.")
                break
            if choice == "b":
                decisions[pair.pair_id] = {"status": "approved_keep_b", "keep": "b"}
                save_review_state(state)
                reviewed_this_session += 1
                approved_this_session += 1
                print(f"Queued merge: keep '{pair.contact_b.display_name()}', remove '{pair.contact_a.display_name()}'.")
                break
            if choice == "m":
                print(f"\nSelect surviving contact:")
                print(f"  [1] Keep A: {pair.contact_a.display_name()} (ID: {pair.contact_a.id})")
                print(f"  [2] Keep B: {pair.contact_b.display_name()} (ID: {pair.contact_b.id})")
                print(f"  [C] Cancel")
                target = _prompt("Target: ").lower()
                if target == "1":
                    decisions[pair.pair_id] = {"status": "approved_keep_a", "keep": "a"}
                    save_review_state(state)
                    reviewed_this_session += 1
                    approved_this_session += 1
                    print(f"Queued merge: keep '{pair.contact_a.display_name()}'.")
                    break
                if target == "2":
                    decisions[pair.pair_id] = {"status": "approved_keep_b", "keep": "b"}
                    save_review_state(state)
                    reviewed_this_session += 1
                    approved_this_session += 1
                    print(f"Queued merge: keep '{pair.contact_b.display_name()}'.")
                    break
                continue
            if choice == "s":
                decisions[pair.pair_id] = {"status": "skipped"}
                save_review_state(state)
                reviewed_this_session += 1
                print("Skipped.")
                break
            if choice == "r":
                decisions[pair.pair_id] = {"status": "rejected"}
                save_review_state(state)
                reviewed_this_session += 1
                print("Marked as NOT a duplicate.")
                break
            if choice == "q":
                save_review_state(state)
                print(f"\nProgress saved ({reviewed_this_session} reviewed this session, {approved_this_session} approved).")
                print("Re-run `contact-cleaner review` anytime to resume.")
                if approved_this_session:
                    print("Run `contact-cleaner merge` to confirm and apply approved merges.")
                return 0
            print("Please enter A, B, S, R, V, M, or Q.\n")

        idx_in_list += 1

    print(f"\nReview complete ({reviewed_this_session} reviewed this session).")
    total_approved = sum(
        1 for d in decisions.values() if isinstance(d, dict) and d.get("status") in ("approved_keep_a", "approved_keep_b")
    )
    if total_approved:
        print(f"{total_approved} merge(s) queued. Run `contact-cleaner merge` to back up and apply them with confirmation.")
    return 0


def _write_and_print_merge_report(
    merged_entries: list[dict[str, Any]],
    skipped_entries: list[dict[str, Any]],
    failed_entries: list[dict[str, Any]],
    backup_path: str | None,
    dry_run: bool,
    mode: str,
    warnings: list[str],
) -> Path | None:
    print(f"\n{SEP}")
    print("MERGE REPORT" + (" (DRY RUN)" if dry_run else ""))
    print(SEP)
    print(f"Mode:    {mode}")
    print(f"Merged:  {len(merged_entries)}")
    print(f"Skipped: {len(skipped_entries)}")
    print(f"Failed:  {len(failed_entries)}")
    if backup_path:
        print(f"Backup:  {backup_path}")

    if merged_entries:
        print("\nMerged contacts:" if not dry_run else "\nWould merge:")
        for i, entry in enumerate(merged_entries, start=1):
            print(
                f"  {i}. Kept \"{entry['kept_name']}\" <- removed \"{entry['removed_name']}\" "
                f"({entry['confidence']}, {entry['score']}%)"
            )
            for item in entry.get("added_items") or []:
                print(f"       + {item}")
            for conflict_note in entry.get("conflicts_resolved") or []:
                print(f"       * Conflict: {conflict_note}")
    else:
        print("\nNo contacts were merged.")

    if skipped_entries:
        print("\nSkipped:")
        for entry in skipped_entries:
            print(f"  - \"{entry['kept_name']}\" <- \"{entry['removed_name']}\" ({entry.get('reason', 'user skipped')})")

    if failed_entries:
        print("\nFailed:")
        for entry in failed_entries:
            print(f"  - \"{entry['kept_name']}\" <- \"{entry['removed_name']}\": {entry.get('error', 'unknown error')}")

    if warnings:
        print("\nWarnings:")
        for w in dict.fromkeys(warnings):
            print(f"  ! {w}")

    report_path: Path | None = None
    if not dry_run:
        ensure_app_dirs()
        stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
        report_path = APP_DIR / f"merge-report-{stamp}.json"
        counter = 1
        while report_path.exists():
            report_path = APP_DIR / f"merge-report-{stamp}-{counter}.json"
            counter += 1
        payload = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "mode": mode,
            "backup_file": backup_path,
            "merged_count": len(merged_entries),
            "skipped_count": len(skipped_entries),
            "failed_count": len(failed_entries),
            "merged": merged_entries,
            "skipped": skipped_entries,
            "failed": failed_entries,
            "warnings": list(dict.fromkeys(warnings)),
        }
        write_json_secure(report_path, payload)
        print(f"\nSaved merge report: {report_path}")
    print(SEP)
    return report_path


def cmd_merge(args: argparse.Namespace) -> int:
    cfg = load_config()

    try:
        report, pairs = load_report()
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    region = (args.default_region or report.get("default_region") or cfg.resolved_region()).upper()
    notes_accessible = bool(report.get("notes_accessible", True))

    try:
        backend = resolve_backend(args.mock)
    except Exception as exc:
        print(f"Error initializing backend: {exc}", file=sys.stderr)
        return 1

    state = load_review_state()
    decisions: dict[str, Any] = state.setdefault("decisions", {})
    level_order = {"low": 0, "medium": 50, "high": 80}
    min_score = level_order.get(args.min_confidence, 80)

    queue: list[tuple[DuplicatePair, Literal["a", "b"]]] = []
    skipped_lower_confidence = 0
    if args.pair:
        match = next((p for p in pairs if p.pair_id == args.pair), None)
        if not match:
            print(f"Error: Pair ID '{args.pair}' not found in report.", file=sys.stderr)
            return 1
        saved = decisions.get(match.pair_id, {})
        keep: Literal["a", "b"] = "b" if saved.get("keep") == "b" else "a"
        queue.append((match, keep))
        mode = "single-pair"
    elif args.all:
        mode = f"merge-all (min-confidence: {args.min_confidence})"
        for p in pairs:
            saved = decisions.get(p.pair_id)
            status = saved.get("status", "pending") if isinstance(saved, dict) else "pending"
            if status in ("merged", "rejected", "skipped"):
                continue
            if p.score < min_score and status == "pending":
                skipped_lower_confidence += 1
                continue
            if status == "approved_keep_b":
                queue.append((p, "b"))
            else:
                # Pair ordering already places the richer record as contact_a
                queue.append((p, "a"))
    else:
        mode = "reviewed-queue"
        for p in pairs:
            saved = decisions.get(p.pair_id)
            if not isinstance(saved, dict):
                continue
            if saved.get("status") == "approved_keep_a":
                queue.append((p, "a"))
            elif saved.get("status") == "approved_keep_b":
                queue.append((p, "b"))

    if not queue:
        if args.all:
            print(f"No pending pairs match --min-confidence {args.min_confidence}.")
            if skipped_lower_confidence:
                print(
                    f"({skipped_lower_confidence} lower-confidence pair(s) were skipped. "
                    "Use `--min-confidence medium` or `--min-confidence low` to include them.)"
                )
        else:
            print("No approved merges are queued.")
            print("Run `contact-cleaner review` first, or use `contact-cleaner merge --all` to merge high-confidence duplicates.")
        return 0

    print(f"Prepared {len(queue)} merge(s) [{mode}].")
    if skipped_lower_confidence:
        print(f"Note: {skipped_lower_confidence} lower-confidence pair(s) excluded (pass --min-confidence medium/low to include).")
    if args.dry_run:
        print("[DRY RUN] No backup will be written and NO contacts will be modified.\n")

    # Track IDs already deleted during this batch (handles transitive duplicates A=B, B=C safely)
    removed_ids_this_run: set[str] = set()
    backup_created_for_run = False
    backup_path_str: str | None = None
    merged_entries: list[dict[str, Any]] = []
    skipped_entries: list[dict[str, Any]] = []
    failed_entries: list[dict[str, Any]] = []
    session_warnings: list[str] = []
    if not notes_accessible:
        session_warnings.append("Notes are restricted by macOS entitlement; existing notes on surviving contacts are left untouched.")

    # For --all mode, create safety backup + show iCloud warning + ask ONE explicit confirmation up front
    if args.all and not args.dry_run:
        print()
        print("You are about to merge the following duplicates without individual review:")
        for idx, (pair, keep) in enumerate(queue, start=1):
            surv = pair.contact_a if keep == "a" else pair.contact_b
            donor = pair.contact_b if keep == "a" else pair.contact_a
            print(f"  {idx}. Keep \"{surv.display_name()}\" <- remove \"{donor.display_name()}\" ({pair.score}%)")
        print()
        print("Conflicts on single-value fields (e.g., Company, Last name) will keep the surviving contact's value.")
        print()

        try:
            print("Creating full safety backup before merging...")
            backup = create_backup(backend, reason="pre-merge-all")
            backup_path_str = str(backup.vcf_path)
            state["last_backup"] = backup.vcf_path.name
            save_review_state(state)
            print(f"Backup created: {backup.vcf_path}")
            backup_created_for_run = True
        except ContactsBackendError as exc:
            _print_backend_error(exc)
            print("Merge aborted. No contacts were modified.", file=sys.stderr)
            return 1

        icloud_likely = bool(report.get("icloud_likely"))
        if icloud_likely or backend.name == "apple-contacts":
            print()
            print("WARNING:")
            print("These changes may sync to iCloud and your iPhone/iPad.")
            print()
            print("A backup has been created.")
            print()
        if not _confirm_yes(f"Proceed with merging all {len(queue)} pair(s)? [y/N] "):
            print("Aborted before modifying any contacts.")
            return 0

    for idx, (pair, keep) in enumerate(queue, start=1):
        plan = plan_merge(pair.contact_a, pair.contact_b, keep=keep, default_region=region)
        survivor_name = plan.keep_contact.display_name()
        donor_name = plan.remove_contact.display_name()

        if plan.keep_contact.id in removed_ids_this_run or plan.remove_contact.id in removed_ids_this_run:
            skipped_entries.append({
                "pair_id": pair.pair_id,
                "kept_name": survivor_name,
                "removed_name": donor_name,
                "reason": "already merged into another record in this run (re-run scan to check remaining)",
            })
            continue

        conflicts_resolved: list[str] = []
        if args.all:
            # In --all mode keep surviving value (A) on conflicts and record them in the merge report
            for conflict in plan.conflicts:
                apply_conflict_choice(plan, conflict, "a")
                conflicts_resolved.append(
                    f"{conflict.display_label}: kept \"{conflict.value_a}\" (ignored \"{conflict.value_b}\")"
                )
        else:
            print(f"\n{SEP}")
            print(f"Merge {idx} / {len(queue)} (Pair {pair.pair_id})")
            print(f"Confidence: {pair.confidence_level} ({pair.score}%)")

            for conflict in plan.conflicts:
                print()
                print("Conflict detected:")
                print()
                print(conflict.display_label)
                print(f"A: {conflict.value_a}")
                print(f"B: {conflict.value_b}")
                print()
                while True:
                    c_choice = _prompt("[A] Keep A\n[B] Keep B\n[S] Skip this field\n\nChoice: ").lower()
                    if c_choice in ("a", "b", "s"):
                        apply_conflict_choice(plan, conflict, "skip" if c_choice == "s" else c_choice)  # type: ignore[arg-type]
                        if c_choice == "b":
                            conflicts_resolved.append(
                                f"{conflict.display_label}: kept \"{conflict.value_b}\" (replaced \"{conflict.value_a}\")"
                            )
                        else:
                            conflicts_resolved.append(
                                f"{conflict.display_label}: kept \"{conflict.value_a}\" (ignored \"{conflict.value_b}\")"
                            )
                        break
                    print("Please enter A, B, or S.")

            print()
            print(f'Merge "{donor_name}" INTO "{survivor_name}"?')
            print()
            print("This will:")
            print(f"- Keep {survivor_name}")
            if plan.added_items:
                print(f"- Add missing fields from {donor_name}:")
                for item in plan.added_items:
                    print(f"    + {item}")
            else:
                print(f"- No additional unique fields needed from {donor_name}")
            print(f"- Remove {donor_name}")
            print()

        entry_summary: dict[str, Any] = {
            "pair_id": pair.pair_id,
            "kept_id": plan.keep_contact.id,
            "kept_name": survivor_name,
            "removed_id": plan.remove_contact.id,
            "removed_name": donor_name,
            "confidence": pair.confidence_level,
            "score": pair.score,
            "added_items": [i for i in plan.added_items if notes_accessible or not i.startswith("Note:")],
            "conflicts_resolved": conflicts_resolved,
        }

        if args.dry_run:
            if not args.all:
                print("[DRY RUN] Skipping actual merge.")
            merged_entries.append(entry_summary)
            continue

        # Standard interactive mode: create backup & show iCloud warning before first merge
        if not backup_created_for_run:
            try:
                print("Creating full safety backup before first merge...")
                backup = create_backup(backend, reason="pre-merge")
                backup_path_str = str(backup.vcf_path)
                state["last_backup"] = backup.vcf_path.name
                save_review_state(state)
                print(f"Backup created: {backup.vcf_path}")
                backup_created_for_run = True
            except ContactsBackendError as exc:
                _print_backend_error(exc)
                print("Merge aborted. No contacts were modified.", file=sys.stderr)
                return 1

            icloud_likely = bool(report.get("icloud_likely"))
            if icloud_likely or backend.name == "apple-contacts":
                print()
                print("WARNING:")
                print("These changes may sync to iCloud and your iPhone/iPad.")
                print()
                print("A backup has been created.")
                print()
                if not _confirm_yes("Continue? [y/N] "):
                    print("Aborted before modifying any contacts.")
                    return 0

        if not args.all and not _confirm_yes("Proceed? [y/N] "):
            print("Skipped this merge.")
            skipped_entries.append({
                "pair_id": pair.pair_id,
                "kept_name": survivor_name,
                "removed_name": donor_name,
                "reason": "skipped by user",
            })
            continue

        try:
            result = backend.apply_merge(
                keep_id=plan.keep_contact.id,
                remove_id=plan.remove_contact.id,
                updated_contact=plan.merged_contact,
                update_notes=notes_accessible,
            )
            for warn in result.get("warnings") or []:
                session_warnings.append(str(warn))
            decisions[pair.pair_id] = {
                "status": "merged",
                "kept_id": plan.keep_contact.id,
                "removed_id": plan.remove_contact.id,
            }
            save_review_state(state)
            removed_ids_this_run.add(plan.remove_contact.id)
            merged_entries.append(entry_summary)
            print(f"Merged \"{donor_name}\" into \"{survivor_name}\".")
        except ContactsBackendError as exc:
            failed_entries.append({
                "pair_id": pair.pair_id,
                "kept_name": survivor_name,
                "removed_name": donor_name,
                "error": str(exc),
            })
            _print_backend_error(exc)
            print("Stopped further merges to keep your data safe. Your backup is intact.", file=sys.stderr)
            _write_and_print_merge_report(
                merged_entries, skipped_entries, failed_entries, backup_path_str, args.dry_run, mode, session_warnings
            )
            return 1

    _write_and_print_merge_report(
        merged_entries, skipped_entries, failed_entries, backup_path_str, args.dry_run, mode, session_warnings
    )
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    try:
        backend = resolve_backend(args.mock)
        record = create_backup(backend, reason="manual")
    except ContactsBackendError as exc:
        _print_backend_error(exc)
        return 1

    state = load_review_state()
    state["last_backup"] = record.vcf_path.name
    save_review_state(state)

    print("Backup created successfully.")
    print(f"vCard:    {record.vcf_path}")
    print(f"Manifest: {record.manifest_path}")
    print(f"Contacts: {record.manifest.get('contact_count')}")
    for warn in record.manifest.get("warnings") or []:
        print(f"Note: {warn}")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    backups = list_backups()
    if not backups:
        print(f"No backups found in {BACKUPS_DIR}.")
        return 1

    selected = None
    if args.backup:
        for b in backups:
            if b.vcf_path.name == args.backup or str(b.vcf_path) == args.backup:
                selected = b
                break
        if selected is None:
            print(f"Backup not found: {args.backup}", file=sys.stderr)
            return 1
    else:
        print("Available backups:")
        for idx, b in enumerate(backups, start=1):
            count = b.manifest.get("contact_count", "?")
            created = b.manifest.get("created_at", "unknown")
            reason = b.manifest.get("reason", "")
            print(f"  [{idx}] {b.vcf_path.name}  ({count} contacts, {created}, {reason})")
        print()
        raw = _prompt("Select backup number (or Q to cancel): ")
        if raw.lower() == "q":
            print("Restore cancelled.")
            return 0
        try:
            num = int(raw)
            if not (1 <= num <= len(backups)):
                raise ValueError
            selected = backups[num - 1]
        except ValueError:
            print("Invalid selection.", file=sys.stderr)
            return 1

    ok, msg = verify_backup_integrity(selected)
    if not ok:
        print(f"Error: {msg}", file=sys.stderr)
        return 1

    print()
    print(f"Selected backup: {selected.vcf_path.name} ({msg})")
    print()
    print("IMPORTANT LIMITATIONS:")
    print("- Restoring a vCard backup is NOT fully transactional in Apple Contacts.")
    print("- Importing may interact with iCloud sync and can create duplicate records.")
    print("- Before restoring, a fresh backup of your CURRENT contacts will be created.")
    print()

    if args.dry_run:
        print("[DRY RUN] Integrity verified. No changes were made.")
        return 0

    if not _confirm_yes("Create a safety backup and restore this vCard backup? [y/N] "):
        print("Restore cancelled.")
        return 0

    try:
        backend = resolve_backend(args.mock)
        safety, result = restore_backup(backend, selected)
    except (ContactsBackendError, ValueError) as exc:
        print(f"Error during restore: {exc}", file=sys.stderr)
        return 1

    print()
    print(f"Pre-restore safety backup saved: {safety.vcf_path}")
    print(f"Restore complete: {result.get('message')} (count: {result.get('count')})")
    for warn in result.get("warnings") or []:
        print(f"Warning: {warn}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config()
    ensure_app_dirs()
    print(f"contact-cleaner v{__version__}")
    print(f"Data dir:          {APP_DIR}")
    print(f"Config file:       {CONFIG_PATH}")
    print(f"Report files:      {REPORT_JSON_PATH}, {REPORT_CSV_PATH}")
    print(f"State file:        {STATE_PATH}")
    print(f"Phone normalizer:  {'phonenumbers' if HAS_PHONENUMBERS else 'built-in country-aware fallback'}")
    print(f"Default region:    {cfg.resolved_region()}")
    print()

    # Contacts backend check
    try:
        backend = resolve_backend(args.mock)
        st = backend.status()
        print(f"Contacts backend:  {st.backend_name}")
        print(f"Authorization:     {st.authorization_status}")
        if st.contact_count is not None:
            print(f"Contact count:     {st.contact_count:,}")
        if st.notes_accessible is not None:
            print(f"Notes accessible:  {'yes' if st.notes_accessible else 'no (macOS entitlement restriction)'}")
        if st.icloud_likely:
            print("iCloud/CardDAV:    likely enabled (merges may sync across Apple devices)")
        if not st.authorized:
            print(f"Action required:   {st.message}")
    except ContactsBackendError as exc:
        print(f"Contacts backend:  unavailable ({exc})")
        if exc.hint:
            print(f"Hint:              {exc.hint}")
    print()

    # AI provider check
    active_provider = cfg.resolved_provider()
    active_endpoint = cfg.resolved_endpoint(provider=active_provider)
    active_model = cfg.resolved_model(provider=active_provider)
    if active_provider == "ollama":
        print(f"AI provider:       ollama (local, offline-first)")
        print(f"Ollama endpoint:   {active_endpoint} (localhost-only)")
        print(f"Configured model:  {active_model or '(none)'}")
    else:
        mode_tag = "online opt-in" if is_cloud_provider(active_provider, active_endpoint) else "local"
        print(f"AI provider:       {active_provider} ({mode_tag})")
        if active_endpoint:
            print(f"AI endpoint:       {active_endpoint}")
        print(f"Configured model:  {active_model or '(none)'}")
        key, env_name = find_api_key(active_provider)
        if key:
            print(f"API key:           configured (via {env_name})")
        else:
            expected = ", ".join(PROVIDER_API_KEY_ENVS.get(active_provider, ()))
            print(f"API key:           not set (export {expected})")

    cli_ok, cli_models, cli_err = list_models_cli()
    if cli_ok:
        print(f"Ollama CLI:        available ({len(cli_models)} model(s): {', '.join(cli_models[:6]) or 'none'})")
    else:
        print(f"Ollama CLI:        unavailable ({cli_err})")
    print()

    # Backups and report status
    backups = list_backups()
    print(f"Backups stored:    {len(backups)} ({BACKUPS_DIR})")
    if backups:
        print(f"Latest backup:     {backups[0].vcf_path.name}")
    if REPORT_JSON_PATH.exists():
        try:
            report, pairs = load_report()
            state = load_review_state()
            decisions = state.get("decisions", {})
            pending = sum(1 for p in pairs if decisions.get(p.pair_id, {}).get("status", "pending") == "pending")
            queued = sum(
                1 for p in pairs
                if decisions.get(p.pair_id, {}).get("status") in ("approved_keep_a", "approved_keep_b")
            )
            print(f"Last scan report:  {report.get('generated_at')} ({len(pairs)} pairs, {pending} pending, {queued} queued)")
        except Exception:
            print("Last scan report:  present (unable to parse)")
    else:
        print("Last scan report:  none (run `contact-cleaner scan`)")
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    if args.reset:
        cfg = AppConfig(default_region=detect_default_region())
        save_config(cfg)
        print(f"Reset configuration to defaults at {CONFIG_PATH}.")
        return 0

    cfg = load_config()
    changed = False

    if args.provider is not None:
        cfg.ai_provider = args.provider
        changed = True
    if args.model is not None:
        if cfg.ai_provider == "ollama":
            cfg.ollama_model = args.model.strip()
        else:
            cfg.cloud_model = args.model.strip()
        changed = True
    if args.endpoint is not None:
        try:
            if cfg.ai_provider == "ollama":
                cfg.ollama_endpoint = validate_localhost_endpoint(args.endpoint)
            else:
                cfg.cloud_endpoint = cfg.resolved_endpoint(args.endpoint, provider=cfg.ai_provider)
        except PrivacyError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        changed = True
    if args.default_region is not None:
        region = args.default_region.strip().upper()
        if len(region) != 2 or not region.isalpha():
            print("Error: --default-region must be a 2-letter ISO country code (e.g., IN, US, GB).", file=sys.stderr)
            return 1
        cfg.default_region = region
        changed = True
    if args.ambiguous_min is not None:
        cfg.ambiguous_min_score = max(0, min(100, args.ambiguous_min))
        changed = True
    if args.ambiguous_max is not None:
        cfg.ambiguous_max_score = max(0, min(100, args.ambiguous_max))
        changed = True
    if args.min_report_score is not None:
        cfg.min_report_score = max(0, min(100, args.min_report_score))
        changed = True
    if args.ai_default:
        cfg.ai_enabled_by_default = True
        changed = True
    if args.no_ai_default:
        cfg.ai_enabled_by_default = False
        changed = True

    if changed:
        save_config(cfg)
        print(f"Saved configuration to {CONFIG_PATH}.")

    print("Current configuration:")
    print(f"  ai_provider:           {cfg.ai_provider}")
    print(f"  ollama_endpoint:       {cfg.ollama_endpoint}")
    print(f"  ollama_model:          {cfg.ollama_model or '(not set)'}")
    print(f"  cloud_model:           {cfg.cloud_model or '(provider default)'}")
    if cfg.cloud_endpoint:
        print(f"  cloud_endpoint:        {cfg.cloud_endpoint}")
    print(f"  default_region:        {cfg.resolved_region()}")
    print(f"  ai_enabled_by_default: {cfg.ai_enabled_by_default}")
    print(f"  min_report_score:      {cfg.min_report_score}")
    print(f"  ambiguous_score_range: {cfg.ambiguous_min_score}..{cfg.ambiguous_max_score}")
    print(f"  ollama_timeout_sec:    {cfg.ollama_timeout_seconds}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="contact-cleaner",
        description="Local, privacy-first duplicate contact detector and safe merger for Apple Contacts.",
    )
    parser.add_argument("--version", action="version", version=f"contact-cleaner {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Scan contacts and generate duplicate report (read-only).")
    ai_grp = p_scan.add_mutually_exclusive_group()
    ai_grp.add_argument("--ai", action="store_true", help="Require AI evaluation for ambiguous pairs.")
    ai_grp.add_argument("--no-ai", action="store_true", help="Skip AI and use deterministic + fuzzy matching only.")
    p_scan.add_argument("--provider", choices=list(SUPPORTED_AI_PROVIDERS), help="AI provider: ollama (local default), gemini, openai, anthropic, or openai-compatible.")
    p_scan.add_argument("--model", help="Override AI model name for this scan.")
    p_scan.add_argument("--endpoint", help="Override AI endpoint (localhost-only for ollama; HTTPS for remote).")
    p_scan.add_argument("--yes-cloud", action="store_true", help="Skip the interactive confirmation prompt when using an online AI provider.")
    p_scan.add_argument("--default-region", help="2-letter ISO country code for local phone parsing (e.g., IN, US).")
    p_scan.add_argument("--mock", help="Use a mock JSON contacts file instead of Apple Contacts.")
    p_scan.set_defaults(func=cmd_scan)

    p_rev = sub.add_parser("review", help="Interactively review duplicates and queue merge decisions (read-only).")
    p_rev.add_argument("--min-confidence", choices=["low", "medium", "high"], default="low")
    p_rev.add_argument("--include-resolved", action="store_true", help="Also display previously skipped/rejected/merged pairs.")
    p_rev.set_defaults(func=cmd_review)

    p_merge = sub.add_parser("merge", help="Back up contacts and apply merges with confirmation and a merge report.")
    p_merge.add_argument("--all", action="store_true", help="Merge all pending duplicate pairs without individual review (creates backup and asks once).")
    p_merge.add_argument("--min-confidence", choices=["low", "medium", "high"], default="high", help="Minimum confidence for --all (default: high).")
    p_merge.add_argument("--dry-run", action="store_true", help="Preview merges and conflicts without modifying contacts.")
    p_merge.add_argument("--pair", help="Merge a single specific pair ID from the report.")
    p_merge.add_argument("--default-region", help="2-letter ISO country code for phone deduplication during merge.")
    p_merge.add_argument("--mock", help="Use a mock JSON contacts file instead of Apple Contacts.")
    p_merge.set_defaults(func=cmd_merge)

    p_bak = sub.add_parser("backup", help="Create a timestamped vCard backup and manifest.")
    p_bak.add_argument("--mock", help="Use a mock JSON contacts file instead of Apple Contacts.")
    p_bak.set_defaults(func=cmd_backup)

    p_res = sub.add_parser("restore", help="Restore contacts from a previous vCard backup (creates safety backup first).")
    p_res.add_argument("--backup", help="Specific backup filename under ~/.local_contact_cleaner/backups/.")
    p_res.add_argument("--dry-run", action="store_true", help="Verify backup integrity without restoring.")
    p_res.add_argument("--mock", help="Use a mock JSON contacts file instead of Apple Contacts.")
    p_res.set_defaults(func=cmd_restore)

    p_stat = sub.add_parser("status", help="Show Contacts access, Ollama status, backups, and report summary.")
    p_stat.add_argument("--mock", help="Use a mock JSON contacts file instead of Apple Contacts.")
    p_stat.set_defaults(func=cmd_status)

    p_cfg = sub.add_parser("config", help="View or update local configuration.")
    p_cfg.add_argument("--provider", choices=list(SUPPORTED_AI_PROVIDERS), help="Set default AI provider (default: ollama local).")
    p_cfg.add_argument("--model", help="Set default model for the active provider (e.g., llama3.2:3b, gemini-2.5-flash, gpt-4o-mini).")
    p_cfg.add_argument("--endpoint", help="Set AI endpoint (localhost-only for ollama; HTTPS required for remote).")
    p_cfg.add_argument("--default-region", help="Set 2-letter ISO default country code for phone parsing.")
    p_cfg.add_argument("--ambiguous-min", type=int, help="Minimum score for Ollama disambiguation.")
    p_cfg.add_argument("--ambiguous-max", type=int, help="Maximum score for Ollama disambiguation.")
    p_cfg.add_argument("--min-report-score", type=int, help="Minimum score to include in scan reports.")
    p_cfg.add_argument("--ai-default", action="store_true", help="Enable Ollama automatically when available.")
    p_cfg.add_argument("--no-ai-default", action="store_true", help="Disable Ollama unless --ai is passed.")
    p_cfg.add_argument("--reset", action="store_true", help="Reset config to defaults.")
    p_cfg.set_defaults(func=cmd_config)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
