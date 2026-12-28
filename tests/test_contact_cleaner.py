"""Comprehensive unit and integration tests for contact-cleaner (mock data only)."""

from __future__ import annotations

import csv
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from contact_cleaner.ai_providers import (
    AIProviderError,
    AnthropicClient,
    GeminiClient,
    OpenAIClient,
    create_ai_client,
    is_cloud_provider,
)
from contact_cleaner.backend import (
    AppleContactsBackend,
    ContactsBackendError,
    MockContactsBackend,
    contacts_to_vcard,
    vcard_to_contacts,
)
from contact_cleaner.backup import create_backup, list_backups, restore_backup, verify_backup_integrity
from contact_cleaner.cli import main as cli_main
from contact_cleaner.config import PrivacyError, validate_localhost_endpoint
from contact_cleaner.matcher import find_duplicate_pairs, is_ambiguous_pair
from contact_cleaner.merger import apply_conflict_choice, plan_merge
from contact_cleaner.models import (
    Birthday,
    Contact,
    LabeledValue,
    PostalAddress,
    SocialProfile,
)
from contact_cleaner.normalize import (
    name_similarity,
    normalize_email,
    normalize_name,
    normalize_phone,
    phones_match,
    phonetic_key,
)
from contact_cleaner.ollama_client import LocalOllamaClient, parse_ai_response
from contact_cleaner.reports import CSV_COLUMNS, write_reports


class TestNormalization(unittest.TestCase):
    def test_india_phone_variants_match(self) -> None:
        variants = [
            "+91 90000 00001",
            "90000 00001",
            "09000000001",
            "+919000000001",
            "0091 90000 00001",
        ]
        parsed = [normalize_phone(v, default_region="IN") for v in variants]
        self.assertTrue(all(p is not None for p in parsed))
        base = parsed[0]
        assert base is not None
        for other in parsed[1:]:
            assert other is not None
            self.assertEqual(phones_match(base, other), "exact", f"{base.raw} vs {other.raw}")

    def test_us_and_uk_phones(self) -> None:
        us_a = normalize_phone("+1 (415) 555-0199", default_region="US")
        us_b = normalize_phone("415-555-0199", default_region="US")
        assert us_a and us_b
        self.assertEqual(phones_match(us_a, us_b), "exact")

        uk_a = normalize_phone("+44 20 7946 0958", default_region="GB")
        uk_b = normalize_phone("020 7946 0958", default_region="GB")
        assert uk_a and uk_b
        self.assertEqual(phones_match(uk_a, uk_b), "exact")

    def test_singapore_8_digit_phone(self) -> None:
        sg_a = normalize_phone("+65 9123 4567", default_region="SG")
        sg_b = normalize_phone("9123 4567", default_region="SG")
        assert sg_a and sg_b
        self.assertEqual(phones_match(sg_a, sg_b), "exact")

    def test_different_explicit_country_codes_do_not_match(self) -> None:
        in_num = normalize_phone("+91 9000000001", default_region="IN")
        us_num = normalize_phone("+1 9000000001", default_region="US")
        assert in_num and us_num
        self.assertEqual(phones_match(in_num, us_num), "none")

    def test_missing_country_code_cross_region_is_possible(self) -> None:
        explicit = normalize_phone("+91 90000 00001", default_region="US")
        local = normalize_phone("90000 00001", default_region="US")
        assert explicit and local
        self.assertEqual(phones_match(explicit, local), "possible")

    def test_short_codes_ignored(self) -> None:
        self.assertIsNone(normalize_phone("12345", default_region="US"))
        self.assertIsNone(normalize_phone("", default_region="IN"))

    def test_email_normalization(self) -> None:
        self.assertEqual(normalize_email("  Alex@Example.COM "), "alex@example.com")
        self.assertEqual(normalize_email("invalid-email"), "")

    def test_name_normalization_and_fuzzy_similarity(self) -> None:
        self.assertEqual(normalize_name("Alex-Rivera"), "alex rivera")
        self.assertEqual(normalize_name("ALEX   RIVERA"), "alex rivera")
        self.assertEqual(normalize_name("José García"), "jose garcia")
        self.assertEqual(normalize_name("Alex Rivera - Work", strip_noise=True), "alex rivera")

        self.assertEqual(name_similarity("Alex Rivera", "alex rivera"), 1.0)
        self.assertEqual(name_similarity("José García", "Jose Garcia"), 1.0)
        self.assertGreaterEqual(name_similarity("Alex Rivera", "AlexRivera"), 0.94)
        self.assertGreaterEqual(name_similarity("Alex Rivera", "Alex Rivera - Work"), 0.90)
        self.assertGreaterEqual(name_similarity("Alex Rivera", "Alex R"), 0.80)
        self.assertLess(name_similarity("Sam Taylor", "Acme Reception"), 0.50)

    def test_phonetic_key_matches_minor_spelling_variants(self) -> None:
        self.assertEqual(phonetic_key("Smith"), phonetic_key("Smyth"))
        self.assertEqual(phonetic_key("Stephen"), phonetic_key("Steven"))


class TestMatchingAndScoring(unittest.TestCase):
    def test_deterministic_high_confidence_match(self) -> None:
        a = Contact(
            id="1",
            full_name="Alex Rivera",
            company="ABC Ltd",
            phones=[LabeledValue("mobile", "+91 90000 00001")],
            emails=[LabeledValue("work", "Alex@example.com")],
        )
        b = Contact(
            id="2",
            full_name="Alex R",
            company="ABC Ltd",
            phones=[LabeledValue("home", "09000000001")],
        )
        pairs = find_duplicate_pairs([a, b], default_region="IN")
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0].confidence_level, "HIGH CONFIDENCE")
        self.assertEqual(pairs[0].match_type, "deterministic")
        self.assertIn("same_phone", pairs[0].score_breakdown)
        self.assertIn("same_company", pairs[0].score_breakdown)

    def test_name_only_match_never_high_confidence(self) -> None:
        a = Contact(id="1", full_name="Alex Rivera", company="Alpha")
        b = Contact(id="2", full_name="Alex Rivera", company="Alpha")
        pairs = find_duplicate_pairs([a, b], default_region="IN")
        self.assertEqual(len(pairs), 1)
        self.assertNotEqual(pairs[0].confidence_level, "HIGH CONFIDENCE")
        self.assertEqual(pairs[0].match_type, "fuzzy")
        self.assertTrue(is_ambiguous_pair(pairs[0]))

    def test_shared_phone_different_names_flagged_ambiguous(self) -> None:
        a = Contact(id="1", full_name="Sam Taylor", company="Acme", phones=[LabeledValue("work", "+91 90000 00099")])
        b = Contact(id="2", full_name="Acme Reception", company="Acme", phones=[LabeledValue("main", "+91 90000 00099")])
        pairs = find_duplicate_pairs([a, b], default_region="IN")
        self.assertEqual(len(pairs), 1)
        self.assertTrue(is_ambiguous_pair(pairs[0]))

    def test_blocking_scales_for_1000_contacts(self) -> None:
        contacts = [
            Contact(
                id=f"c-{i}",
                first_name=f"Person{i}",
                last_name=f"Last{i}",
                full_name=f"Person{i} Last{i}",
                phones=[LabeledValue("mobile", f"+1 415 {500 + (i // 100):03d} {i:04d}")],
                emails=[LabeledValue("work", f"person{i}@domain{i % 50}.example")],
            )
            for i in range(1000)
        ]
        # Inject one true duplicate
        contacts.append(
            Contact(
                id="dup-1",
                first_name="Person42",
                last_name="Last42",
                full_name="Person42 Last42",
                phones=[LabeledValue("home", "4155000042")],
            )
        )
        pairs = find_duplicate_pairs(contacts, default_region="US", min_report_score=50)
        self.assertTrue(any({p.contact_a.id, p.contact_b.id} == {"c-42", "dup-1"} for p in pairs))


class TestPrivacyAndOllama(unittest.TestCase):
    def test_localhost_endpoint_validation(self) -> None:
        self.assertEqual(validate_localhost_endpoint("http://127.0.0.1:11434/"), "http://127.0.0.1:11434")
        self.assertEqual(validate_localhost_endpoint("http://localhost:11434"), "http://localhost:11434")
        self.assertEqual(validate_localhost_endpoint("http://[::1]:11434"), "http://[::1]:11434")

        for forbidden in (
            "https://api.openai.com/v1",
            "https://generativelanguage.googleapis.com",
            "https://api.anthropic.com",
            "http://192.168.1.50:11434",
            "http://example.com:11434",
            "ftp://127.0.0.1:11434",
        ):
            with self.assertRaises(PrivacyError):
                validate_localhost_endpoint(forbidden)

    def test_parse_ai_response_variants(self) -> None:
        ok = parse_ai_response('{"same_person": true, "confidence": 97, "reason": "Same phone and company."}', model="llama3.2:3b")
        assert ok is not None
        self.assertIs(ok.same_person, True)
        self.assertEqual(ok.confidence, 97)

        uncertain = parse_ai_response('{"same_person": "uncertain", "confidence": 51, "reason": "Shared office line."}')
        assert uncertain is not None
        self.assertEqual(uncertain.same_person, "uncertain")

        wrapped = parse_ai_response('Sure! Here is JSON:\n{"same_person": false, "confidence": 88, "reason": "Different people."}')
        assert wrapped is not None
        self.assertIs(wrapped.same_person, False)

        # Invalid payloads
        self.assertIsNone(parse_ai_response("not json at all"))
        self.assertIsNone(parse_ai_response('{"same_person": "maybe", "confidence": 50, "reason": "x"}'))
        self.assertIsNone(parse_ai_response('{"same_person": true, "confidence": 150, "reason": "x"}'))
        self.assertIsNone(parse_ai_response('{"same_person": true, "reason": "missing confidence"}'))

    def test_evaluate_pair_retries_once_then_uncertain(self) -> None:
        client = LocalOllamaClient(endpoint="http://127.0.0.1:11434", model="test-model")
        a = Contact(id="1", full_name="Alex A")
        b = Contact(id="2", full_name="Alex B")

        # First call invalid JSON, second call valid JSON
        with mock.patch.object(
            client,
            "_generate_once",
            side_effect=["broken output", '{"same_person": true, "confidence": 81, "reason": "Looks same."}'],
        ) as mocked:
            result = client.evaluate_pair(a, b)
            self.assertEqual(mocked.call_count, 2)
            self.assertIs(result.same_person, True)
            self.assertEqual(result.confidence, 81)

        # Twice invalid -> uncertain fallback
        with mock.patch.object(client, "_generate_once", side_effect=["bad1", "bad2"]) as mocked:
            result = client.evaluate_pair(a, b)
            self.assertEqual(mocked.call_count, 2)
            self.assertEqual(result.same_person, "uncertain")
            self.assertFalse(result.raw_valid)

    def test_cloud_providers_opt_in_and_mocked_requests(self) -> None:
        a = Contact(id="1", full_name="Alex A", phones=[LabeledValue("mobile", "+1 415 555 0101")], note="SECRET NOTE")
        b = Contact(id="2", full_name="Alex B", phones=[LabeledValue("home", "+1 415 555 0101")])

        self.assertFalse(is_cloud_provider("ollama"))
        self.assertTrue(is_cloud_provider("gemini"))
        self.assertTrue(is_cloud_provider("openai"))
        self.assertTrue(is_cloud_provider("anthropic"))
        self.assertFalse(is_cloud_provider("openai-compatible", "http://127.0.0.1:1234/v1"))

        # Gemini uses x-goog-api-key header (NOT query string) and omits notes/IDs
        gem = create_ai_client("gemini", model="gemini-2.5-flash")
        self.assertIsInstance(gem, GeminiClient)
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-gem-secret"}, clear=False):
            gem.resolve_and_verify_model()
        with mock.patch("contact_cleaner.ai_providers._post_json") as post_mock:
            post_mock.return_value = {
                "candidates": [{
                    "content": {
                        "parts": [{"text": '{"same_person": true, "confidence": 91, "reason": "Same phone."}'}]
                    }
                }]
            }
            res = gem.evaluate_pair(a, b)
            self.assertIs(res.same_person, True)
            self.assertEqual(res.model, "gemini:gemini-2.5-flash")
            url_called, body_called = post_mock.call_args[0][0], post_mock.call_args[0][1]
            headers_called = post_mock.call_args[1]["headers"]
            self.assertNotIn("test-gem-secret", url_called)
            self.assertEqual(headers_called["x-goog-api-key"], "test-gem-secret")
            prompt_sent = body_called["contents"][0]["parts"][0]["text"]
            self.assertNotIn("SECRET NOTE", prompt_sent)

        # OpenAI sends Authorization Bearer header
        oa = create_ai_client("openai", model="gpt-4o-mini")
        self.assertIsInstance(oa, OpenAIClient)
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test-oa-secret"}, clear=False):
            oa.resolve_and_verify_model()
        with mock.patch("contact_cleaner.ai_providers._post_json") as post_mock:
            post_mock.return_value = {
                "choices": [{"message": {"content": '{"same_person": false, "confidence": 85, "reason": "Different."}'}}]
            }
            res = oa.evaluate_pair(a, b)
            self.assertIs(res.same_person, False)
            self.assertEqual(post_mock.call_args[1]["headers"]["Authorization"], "Bearer test-oa-secret")

        # Anthropic sends x-api-key header
        ant = create_ai_client("anthropic", model="claude-haiku-4-5")
        self.assertIsInstance(ant, AnthropicClient)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-ant-secret"}, clear=False):
            ant.resolve_and_verify_model()
        with mock.patch("contact_cleaner.ai_providers._post_json") as post_mock:
            post_mock.return_value = {
                "content": [{"text": '{"same_person": "uncertain", "confidence": 55, "reason": "Unsure."}'}]
            }
            res = ant.evaluate_pair(a, b)
            self.assertEqual(res.same_person, "uncertain")
            self.assertEqual(post_mock.call_args[1]["headers"]["x-api-key"], "test-ant-secret")

        # Remote openai-compatible rejects plain http://
        compat_bad = create_ai_client("openai-compatible", model="x", endpoint="http://remote.example.com/v1")
        with self.assertRaises(PrivacyError):
            compat_bad.resolve_and_verify_model()

        # Missing key raises clear AIProviderError
        gem_nokey = create_ai_client("gemini")
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": "", "CONTACT_CLEANER_API_KEY": ""}, clear=False):
            with self.assertRaises(AIProviderError):
                gem_nokey.resolve_and_verify_model()


class TestMergeBackupAndReports(unittest.TestCase):
    def test_lossless_merge_and_conflict_handling(self) -> None:
        a = Contact(
            id="a",
            first_name="Alex",
            last_name="Rivera",
            full_name="Alex Rivera",
            company="ABC Ltd",
            job_title="Engineer",
            phones=[LabeledValue("mobile", "+91 90000 00001")],
            emails=[LabeledValue("work", "Alex@example.com")],
            addresses=[PostalAddress(label="work", street="42 Example Road", city="Bengaluru", country="India")],
            birthday=Birthday(year=None, month=5, day=14),
            note="Original note.",
            urls=[LabeledValue("home", "https://example.com/alex")],
            social_profiles=[SocialProfile(label="GitHub", service="GitHub", username="alex-example", url="https://github.com/alex-example")],
        )
        b = Contact(
            id="b",
            first_name="Alex",
            last_name="R",
            full_name="Alex R",
            nickname="AR",
            company="XYZ Ltd",
            phones=[
                LabeledValue("iPhone", "09000000001"),  # duplicate of a
                LabeledValue("home", "+91 80 2000 0002"),  # unique
            ],
            emails=[
                LabeledValue("home", "alex@example.com"),  # duplicate of a
                LabeledValue("other", "alt@example.org"),  # unique
            ],
            addresses=[PostalAddress(label="home", street="10 Example St", city="Mumbai", country="India")],
            birthday=Birthday(year=1992, month=5, day=14),
            note="Extra note.",
            urls=[LabeledValue("blog", "https://blog.example.com")],
            social_profiles=[SocialProfile(label="LinkedIn", service="LinkedIn", username="alex-r", url="https://linkedin.com/in/alex-r")],
        )
        plan = plan_merge(a, b, keep="a", default_region="IN")

        # Unique multi-value fields preserved
        self.assertEqual(len(plan.merged_contact.phones), 2)
        self.assertEqual(len(plan.merged_contact.emails), 2)
        self.assertEqual(len(plan.merged_contact.addresses), 2)
        self.assertEqual(len(plan.merged_contact.urls), 2)
        self.assertEqual(len(plan.merged_contact.social_profiles), 2)
        # Missing single-value fields filled
        self.assertEqual(plan.merged_contact.nickname, "AR")
        self.assertEqual(plan.merged_contact.birthday.year if plan.merged_contact.birthday else None, 1992)
        # Both notes preserved
        self.assertIn("Original note.", plan.merged_contact.note)
        self.assertIn("Extra note.", plan.merged_contact.note)
        self.assertTrue(plan.notes_merged)
        # Conflicts surfaced (company & last_name)
        conflict_fields = {c.field_name for c in plan.conflicts}
        self.assertIn("company", conflict_fields)
        self.assertIn("last_name", conflict_fields)

        # Apply conflict choice B for company
        company_conflict = next(c for c in plan.conflicts if c.field_name == "company")
        apply_conflict_choice(plan, company_conflict, "b")
        self.assertEqual(plan.merged_contact.company, "XYZ Ltd")

        # Apply conflict choice skip for last_name (keeps A)
        ln_conflict = next(c for c in plan.conflicts if c.field_name == "last_name")
        apply_conflict_choice(plan, ln_conflict, "skip")
        self.assertEqual(plan.merged_contact.last_name, "Rivera")

    def test_backup_manifest_checksum_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fixture = tmp_path / "contacts.json"
            backups_dir = tmp_path / "backups"
            example = Path(__file__).resolve().parents[1] / "examples" / "mock_contacts.json"
            shutil.copy2(example, fixture)

            backend = MockContactsBackend(fixture)
            original_count = len(backend.fetch_all().contacts)

            rec = create_backup(backend, backups_dir=backups_dir, reason="unit-test")
            self.assertTrue(rec.vcf_path.exists())
            self.assertTrue(rec.manifest_path.exists())
            self.assertEqual(rec.manifest["contact_count"], original_count)
            self.assertEqual(oct(rec.vcf_path.stat().st_mode & 0o777), "0o600")
            ok, _ = verify_backup_integrity(rec)
            self.assertTrue(ok)

            # Simulate deleting one contact via merge
            all_c = backend.fetch_all().contacts
            plan = plan_merge(all_c[0], all_c[1], keep="a", default_region="IN")
            backend.apply_merge(all_c[0].id, all_c[1].id, plan.merged_contact)
            self.assertEqual(len(backend.fetch_all().contacts), original_count - 1)

            # Restore should create a pre-restore safety backup and restore missing ID
            safety, result = restore_backup(backend, rec, backups_dir=backups_dir)
            self.assertTrue(safety.vcf_path.exists())
            self.assertEqual(result["count"], 1)
            self.assertEqual(len(backend.fetch_all().contacts), original_count)
            self.assertEqual(len(list_backups(backups_dir=backups_dir)), 2)

    def test_apple_backend_jxa_fallback_on_134092(self) -> None:
        backend = AppleContactsBackend(bridge_path=Path("/nonexistent/bridge"))
        dummy = Contact(id="a", full_name="Pat Morgan")

        err_134092 = ContactsBackendError("Cocoa error 134092", code="notes_fault_134092")
        with (
            mock.patch.object(backend, "_run_bridge", side_effect=err_134092),
            mock.patch("contact_cleaner.backend._apply_merge_via_jxa", return_value={"ok": True, "warnings": ["fallback"]}) as jxa_mock,
        ):
            res = backend.apply_merge("a", "b", dummy, update_notes=False)
            self.assertTrue(res["ok"])
            jxa_mock.assert_called_once_with("a", "b", dummy)

        err_other = ContactsBackendError("Permission denied", code="permission_denied")
        with (
            mock.patch.object(backend, "_run_bridge", side_effect=err_other),
            mock.patch("contact_cleaner.backend._apply_merge_via_jxa") as jxa_mock,
        ):
            with self.assertRaises(ContactsBackendError):
                backend.apply_merge("a", "b", dummy, update_notes=False)
            jxa_mock.assert_not_called()

    def test_vcard_roundtrip(self) -> None:
        sample = [
            Contact(
                id="vc-1",
                first_name="Jane",
                last_name="Doe",
                full_name="Jane Doe",
                company="Widgets",
                phones=[LabeledValue("mobile", "+1 415 555 0100")],
                emails=[LabeledValue("work", "jane@widgets.example")],
                note="Line 1\nLine 2",
            )
        ]
        vcf = contacts_to_vcard(sample)
        parsed = vcard_to_contacts(vcf)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].id, "vc-1")
        self.assertEqual(parsed[0].full_name, "Jane Doe")
        self.assertEqual(parsed[0].note, "Line 1\nLine 2")

    def test_report_csv_columns_and_cli_mock_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fixture = tmp_path / "contacts.json"
            example = Path(__file__).resolve().parents[1] / "examples" / "mock_contacts.json"
            shutil.copy2(example, fixture)

            # Redirect APP_DIR/HOME-based paths by patching storage/cli module constants cleanly
            app_dir = tmp_path / ".local_contact_cleaner"
            cfg_path = app_dir / "config.json"
            rep_json = app_dir / "report.json"
            rep_csv = app_dir / "report.csv"
            state_path = app_dir / "state.json"
            backups_dir = app_dir / "backups"

            with (
                mock.patch("contact_cleaner.storage.APP_DIR", app_dir),
                mock.patch("contact_cleaner.storage.CONFIG_PATH", cfg_path),
                mock.patch("contact_cleaner.storage.REPORT_JSON_PATH", rep_json),
                mock.patch("contact_cleaner.storage.REPORT_CSV_PATH", rep_csv),
                mock.patch("contact_cleaner.storage.STATE_PATH", state_path),
                mock.patch("contact_cleaner.storage.BACKUPS_DIR", backups_dir),
                mock.patch("contact_cleaner.config.APP_DIR", app_dir),
                mock.patch("contact_cleaner.config.CONFIG_PATH", cfg_path),
                mock.patch("contact_cleaner.reports.REPORT_JSON_PATH", rep_json),
                mock.patch("contact_cleaner.reports.REPORT_CSV_PATH", rep_csv),
                mock.patch("contact_cleaner.backup.BACKUPS_DIR", backups_dir),
                mock.patch("contact_cleaner.cli.APP_DIR", app_dir),
                mock.patch("contact_cleaner.cli.CONFIG_PATH", cfg_path),
                mock.patch("contact_cleaner.cli.REPORT_JSON_PATH", rep_json),
                mock.patch("contact_cleaner.cli.REPORT_CSV_PATH", rep_csv),
                mock.patch("contact_cleaner.cli.STATE_PATH", state_path),
                mock.patch("contact_cleaner.cli.BACKUPS_DIR", backups_dir),
            ):
                rc = cli_main(["scan", "--no-ai", "--default-region", "IN", "--mock", str(fixture)])
                self.assertEqual(rc, 0)
                self.assertTrue(rep_json.exists())
                self.assertTrue(rep_csv.exists())
                self.assertEqual(oct(rep_json.stat().st_mode & 0o777), "0o600")

                with rep_csv.open("r", encoding="utf-8") as fh:
                    reader = csv.DictReader(fh)
                    self.assertEqual(reader.fieldnames, CSV_COLUMNS)
                    rows = list(reader)
                    self.assertGreaterEqual(len(rows), 3)

                # Verify config rejects non-local endpoint
                rc_bad = cli_main(["config", "--endpoint", "https://api.openai.com"])
                self.assertEqual(rc_bad, 1)

                # Verify backup works on mock
                rc_bak = cli_main(["backup", "--mock", str(fixture)])
                self.assertEqual(rc_bak, 0)
                self.assertEqual(len(list_backups(backups_dir=backups_dir)), 1)

                # Verify review accepts [A] Keep A and [Q] Quit (saves resume state without merging!)
                before_count = len(json.loads(fixture.read_text())["contacts"])
                with mock.patch("builtins.input", side_effect=["a", "q"]):
                    rc_rev = cli_main(["review"])
                    self.assertEqual(rc_rev, 0)
                after_review_count = len(json.loads(fixture.read_text())["contacts"])
                self.assertEqual(before_count, after_review_count)

                # Verify merge --dry-run does not modify mock contacts
                with mock.patch("builtins.input", side_effect=["a", "a", "a", "a"]):
                    rc_dry = cli_main(["merge", "--dry-run", "--mock", str(fixture)])
                    self.assertEqual(rc_dry, 0)
                self.assertEqual(len(json.loads(fixture.read_text())["contacts"]), before_count)

                # Verify merge with explicit 'n' does NOT merge (mock has icloud_likely=False -> 2 conflict choices + Proceed?)
                with mock.patch("builtins.input", side_effect=["a", "a", "n"]):
                    rc_skip = cli_main(["merge", "--mock", str(fixture)])
                    self.assertEqual(rc_skip, 0)
                self.assertEqual(len(json.loads(fixture.read_text())["contacts"]), before_count)

                # Verify merge with explicit 'y' merges safely AND deduplicates 09000000001 against +91 90000 00001
                with mock.patch("builtins.input", side_effect=["a", "a", "y"]):
                    rc_merge = cli_main(["merge", "--mock", str(fixture)])
                    self.assertEqual(rc_merge, 0)
                after_contacts = json.loads(fixture.read_text())["contacts"]
                self.assertEqual(len(after_contacts), before_count - 1)
                alex = next(c for c in after_contacts if c["id"] == "mock-001")
                self.assertEqual(len(alex["phones"]), 2)  # +91 90000 00001 and +91 80 2000 0002 (09000000001 deduped!)
                self.assertEqual(len(alex["emails"]), 2)  # Alex@example.com and alex.personal@example.org
                self.assertEqual(alex["nickname"], "AR")
                self.assertIn("Met at macOS developer summit.", alex["note"])
                self.assertIn("Has backup personal email.", alex["note"])
                # Verify both merge report JSON files were written without overwriting
                merge_reports = list(app_dir.glob("merge-report-*.json"))
                self.assertEqual(len(merge_reports), 2)
                counts = {json.loads(p.read_text())["merged_count"] for p in merge_reports}
                self.assertEqual(counts, {0, 1})

    def test_cli_merge_all_and_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fixture = tmp_path / "contacts.json"
            example = Path(__file__).resolve().parents[1] / "examples" / "mock_contacts.json"
            shutil.copy2(example, fixture)

            app_dir = tmp_path / ".local_contact_cleaner"
            cfg_path = app_dir / "config.json"
            rep_json = app_dir / "report.json"
            rep_csv = app_dir / "report.csv"
            state_path = app_dir / "state.json"
            backups_dir = app_dir / "backups"

            with (
                mock.patch("contact_cleaner.storage.APP_DIR", app_dir),
                mock.patch("contact_cleaner.storage.CONFIG_PATH", cfg_path),
                mock.patch("contact_cleaner.storage.REPORT_JSON_PATH", rep_json),
                mock.patch("contact_cleaner.storage.REPORT_CSV_PATH", rep_csv),
                mock.patch("contact_cleaner.storage.STATE_PATH", state_path),
                mock.patch("contact_cleaner.storage.BACKUPS_DIR", backups_dir),
                mock.patch("contact_cleaner.config.APP_DIR", app_dir),
                mock.patch("contact_cleaner.config.CONFIG_PATH", cfg_path),
                mock.patch("contact_cleaner.reports.REPORT_JSON_PATH", rep_json),
                mock.patch("contact_cleaner.reports.REPORT_CSV_PATH", rep_csv),
                mock.patch("contact_cleaner.backup.BACKUPS_DIR", backups_dir),
                mock.patch("contact_cleaner.cli.APP_DIR", app_dir),
                mock.patch("contact_cleaner.cli.CONFIG_PATH", cfg_path),
                mock.patch("contact_cleaner.cli.REPORT_JSON_PATH", rep_json),
                mock.patch("contact_cleaner.cli.REPORT_CSV_PATH", rep_csv),
                mock.patch("contact_cleaner.cli.STATE_PATH", state_path),
                mock.patch("contact_cleaner.cli.BACKUPS_DIR", backups_dir),
            ):
                cli_main(["scan", "--no-ai", "--default-region", "IN", "--mock", str(fixture)])
                before = len(json.loads(fixture.read_text())["contacts"])

                # Dry run with --all modifies nothing
                rc_dry = cli_main(["merge", "--all", "--dry-run", "--mock", str(fixture)])
                self.assertEqual(rc_dry, 0)
                self.assertEqual(len(json.loads(fixture.read_text())["contacts"]), before)

                # Declining --all confirmation modifies nothing
                with mock.patch("builtins.input", side_effect=["n"]):
                    rc_no = cli_main(["merge", "--all", "--mock", str(fixture)])
                    self.assertEqual(rc_no, 0)
                self.assertEqual(len(json.loads(fixture.read_text())["contacts"]), before)

                # Confirming --all merges all high-confidence pairs and writes a merge report
                with mock.patch("builtins.input", side_effect=["y"]):
                    rc_yes = cli_main(["merge", "--all", "--mock", str(fixture)])
                    self.assertEqual(rc_yes, 0)
                after = len(json.loads(fixture.read_text())["contacts"])
                self.assertEqual(after, before - 2)  # Alex + José high-confidence pairs
                merge_reports = list(app_dir.glob("merge-report-*.json"))
                self.assertEqual(len(merge_reports), 1)
                mr = json.loads(merge_reports[0].read_text())
                self.assertEqual(mr["merged_count"], 2)


if __name__ == "__main__":
    unittest.main()
