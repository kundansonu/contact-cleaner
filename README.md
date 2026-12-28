# contact-cleaner

A production-ready, privacy-first **local macOS CLI** that detects and safely merges duplicate contacts directly in **Apple Contacts / iCloud Contacts** using deterministic matching, fuzzy scoring, and optional **local Ollama** AI assistance.

## Privacy Guarantee

**Local-first by default — all contact data stays on your Mac unless you explicitly opt in to an online AI provider.**

- Default AI provider is **local Ollama** (`http://127.0.0.1:11434`, `localhost`, or `::1`). Non-local Ollama endpoints are rejected with a `PrivacyError`, and `HTTP_PROXY` / `HTTPS_PROXY` env vars are bypassed.
- **Optional Online AI (explicit opt-in only):** You can optionally choose `gemini`, `openai`, `anthropic`, or an `openai-compatible` HTTPS API for ambiguous matches.
  - Contact data is **never** sent online unless you explicitly pick a cloud provider **and** confirm the prompt (`--yes-cloud` skips the prompt for scripting).
  - Only minimal fields (`name`, `company`, `phones`, `emails`, `addresses`, `job_title`, `birthday`) of ambiguous pairs are sent — **contact IDs and notes are omitted**.
  - API keys are read from environment variables only (never saved to disk, reports, URL query strings, or logs).
- Does **NOT** collect analytics or telemetry.
- Never downloads Ollama models automatically.
- Never automatically merges or deletes contacts without explicit user confirmation.
- Stores all reports, state, config, and backups under `~/.local_contact_cleaner/` with strict owner-only permissions (`0700` directories, `0600` files).

## Architecture

- **Native macOS Bridge (`native/contacts_bridge.swift` → `bin/contacts-bridge`)**: Uses Apple's official `Contacts.framework` (`CNContactStore`, `CNContactVCardSerialization`, `CNSaveRequest`). Does **not** require the Contacts app to be open and handles thousands of contacts quickly.
- **Python 3 CLI (`src/contact_cleaner/`)**: Handles country-aware normalization (`phonenumbers` when installed + built-in fallback), blocking/indexing, explainable scoring, strict localhost Ollama JSON evaluation, conservative lossless merge planning, conflict prompts, timestamped vCard backups, and resumable interactive review.

## Requirements

- macOS with Xcode Command Line Tools (`swiftc`) — run `xcode-select --install` if needed.
- Python 3.10+.
- Optional: [Ollama](https://ollama.com) running locally with a model you choose (e.g., `llama3.2:3b`, `llama3.1`, `qwen2.5`, `qwen3:8b`, `mistral`).

## Installation

```bash
unzip contact-cleaner-macos.zip
cd contact-cleaner
./install.sh
```

The installer:
1. Verifies macOS, Python 3.10+, and `swiftc`.
2. Checks `ollama list` (without downloading any model).
3. Compiles `native/contacts_bridge.swift` into `bin/contacts-bridge`.
4. Creates `.venv` and installs optional `phonenumbers` (gracefully falls back offline).
5. Symlinks `contact-cleaner` into `/opt/homebrew/bin`, `/usr/local/bin`, or `~/.local/bin`.

### macOS Contacts Permissions

On first run against Apple Contacts, macOS will ask for permission. If denied or skipped, grant access to Terminal (or your controlling app such as iTerm, Warp, or VS Code) in:

**System Settings → Privacy & Security → Contacts**

> **Notes entitlement & error `134092`:** Unsigned/local CLI binaries lack Apple's restricted `com.apple.developer.contacts.notes` entitlement. On macOS, calling `CNContactStore.execute` on a contact that has an underlying note can fail with `NSCocoaErrorDomain Code=134092`. `contact-cleaner` handles this automatically:
> - During `scan` and `export-vcf`, it retries without `CNContactNoteKey` if macOS blocks it.
> - During `merge`, if `Contacts.framework` returns error `134092`, it seamlessly falls back to the Contacts app scripting bridge (`osascript -l JavaScript` / JXA), which runs inside Apple's entitled Contacts app and preserves notes from both records.
> - On first fallback use, macOS may prompt for Automation permission (**System Settings → Privacy & Security → Automation → Terminal → Contacts**).

## Quick Start

```bash
# Check permissions, Contacts count, Ollama status, and backups
contact-cleaner status

# Configure your preferred local Ollama model (optional)
contact-cleaner config --model llama3.2:3b
# Or use an environment variable:
export CONTACT_CLEANER_MODEL="llama3.2:3b"

# Set your default phone country code (e.g., IN, US, GB)
contact-cleaner config --default-region IN

# 1. Scan Apple Contacts (read-only)
contact-cleaner scan                 # Uses configured provider (default: local Ollama)
contact-cleaner scan --no-ai         # Deterministic + fuzzy matching only (100% offline)

# Optional: use an online AI API key for ambiguous pairs (explicit opt-in)
export GEMINI_API_KEY="your-gemini-key"
contact-cleaner scan --ai --provider gemini
# Or OpenAI:
export OPENAI_API_KEY="your-openai-key"
contact-cleaner scan --ai --provider openai --model gpt-4o-mini
# Or Anthropic:
export ANTHROPIC_API_KEY="your-anthropic-key"
contact-cleaner scan --ai --provider anthropic
# Or any OpenAI-compatible HTTPS API (OpenRouter, Groq, DeepSeek, etc.):
export CONTACT_CLEANER_API_KEY="your-key"
contact-cleaner scan --ai --provider openai-compatible --endpoint https://openrouter.ai/api/v1 --model openai/gpt-4o-mini

# 2. Interactively review matches (read-only; queues choices for merge)
contact-cleaner review

# 3. Preview approved merges without touching Contacts
contact-cleaner merge --dry-run

# 4. Back up and apply approved merges with per-merge confirmation
contact-cleaner merge
```

## All Commands

| Command | Description |
| --- | --- |
| `contact-cleaner scan [--ai \| --no-ai] [--provider NAME] [--model NAME] [--endpoint URL] [--yes-cloud] [--default-region CC] [--mock FILE]` | Read contacts, run multi-stage detection, generate `report.json` and `report.csv`. Never modifies Contacts. |
| `contact-cleaner review [--min-confidence low\|medium\|high] [--include-resolved]` | Resumable interactive review UI. Queues `[A]` Keep A / `[B]` Keep B / `[M]` Manual target / `[S]` Skip / `[R]` Reject decisions in `state.json`. Never modifies Contacts. |
| `contact-cleaner merge [--all] [--min-confidence high\|medium\|low] [--dry-run] [--pair ID] [--mock FILE]` | Creates a full vCard backup, warns about iCloud sync, resolves conflicts interactively (or keeps surviving value in `--all` mode), asks for confirmation, and prints/saves a full merge report (`merge-report-YYYY-MM-DD-HHMMSS.json`). |
| `contact-cleaner backup [--mock FILE]` | Creates a timestamped `.vcf` backup + SHA-256 `.manifest.json` under `~/.local_contact_cleaner/backups/`. |
| `contact-cleaner restore [--backup FILE] [--dry-run] [--mock FILE]` | Verifies checksum, creates a pre-restore safety backup of current Contacts, and imports the selected `.vcf` backup. |
| `contact-cleaner status [--mock FILE]` | Displays authorization status, backend info, phone normalizer mode, Ollama status, backup count, and scan summary. |
| `contact-cleaner config [--provider ...] [--model ...] [--endpoint ...] [--default-region ...] [--reset]` | Views or updates `~/.local_contact_cleaner/config.json` (defaults to local `ollama`; validates localhost for Ollama and HTTPS for remote APIs). |

## Safe Testing with Mock Contacts

You can test the entire workflow safely without touching Apple Contacts:

```bash
cp examples/mock_contacts.json /tmp/test_contacts.json
contact-cleaner scan --no-ai --default-region IN --mock /tmp/test_contacts.json
contact-cleaner review
contact-cleaner merge --dry-run --mock /tmp/test_contacts.json
```

## Duplicate Detection & Scoring

1. **Blocking / Indexing** (scales smoothly to thousands of contacts): normalized phone, national significant digits, exact email, name prefix, phonetic key (Soundex-inspired), company (capped at 200 per generic block), non-freemail corporate domain, and birthday month-day.
2. **Country-aware Normalization**:
   - Uses `phonenumbers` when installed; otherwise falls back to a built-in country-aware parser that never blindly assumes 10 digits.
   - Recognizes `+91 90000 00001`, `90000 00001`, `09000000001`, and `+919000000001` (with region `IN`).
   - Prevents false matches between numbers with explicit *different* country codes.
3. **Explainable Scoring**:
   - Exact normalized phone: `+60` (missing country code digit match: `+45`)
   - Exact normalized email: `+60`
   - Exact normalized name: `+30` / Very similar (≥90%): `+25` / Similar (≥80%): `+18` / Moderate (≥70%): `+12`
   - Same company: `+10` / Same job title: `+5` / Same address: `+10` / Same URL: `+8`
   - Same full birthday: `+15` (month & day only: `+8`)
   - Name-only matches are capped at `65` so they are never classified as `HIGH CONFIDENCE`.
4. **Confidence Bands**: `HIGH CONFIDENCE` (≥80), `MEDIUM CONFIDENCE` (50–79), `LOW CONFIDENCE` (30–49).
5. **Local Ollama Disambiguation**: Only ambiguous pairs (default score 30–89, or high score with sharply different names) are sent to Ollama. Responses are strictly validated for `{"same_person": true|false|"uncertain", "confidence": 0-100, "reason": "..."}` with one automatic retry on invalid JSON.

## Data Preservation & Conflict Handling

When merging contact B into contact A:
- Preserves **all** unique phone numbers, emails, postal addresses, URLs, social profiles, and labels.
- Combines non-identical notes with a separator instead of dropping either note.
- Fills missing single-value fields (company, job title, department, nickname, birthday, name parts).
- When both records have conflicting values for a single-value field, prompts you explicitly:
  - `[A] Keep A`
  - `[B] Keep B`
  - `[S] Skip this field`

## iCloud Sync & Restore Limitations

- Changes made to iCloud/CardDAV contacts may sync across your iPhone, iPad, and other Macs. `contact-cleaner merge` warns you explicitly before the first merge after creating a backup.
- Restoring a `.vcf` backup through Apple Contacts APIs is **not fully transactional**: importing a vCard adds contacts into your default container and can create duplicates if records already exist, and may interact unpredictably with iCloud sync. `contact-cleaner restore` always verifies the backup's SHA-256 checksum and takes a fresh pre-restore backup of your current Contacts first.

## Local Files & Security

All local state lives in `~/.local_contact_cleaner/` (mode `0700`):

- `config.json` (`0600`) — local endpoint, model, region, and thresholds
- `report.json` (`0600`) — full duplicate report with contact details (needed for review/merge)
- `report.csv` (`0600`) — spreadsheet-friendly summary report
- `state.json` (`0600`) — review decisions and resume state
- `backups/contacts-YYYY-MM-DD-HHMMSS.vcf` (`0600`) — full vCard backups
- `backups/contacts-YYYY-MM-DD-HHMMSS.manifest.json` (`0600`) — contact count, timestamp, SHA-256 checksum

Because `report.json`, `report.csv`, and `backups/` contain contact information, keep them private and delete them when no longer needed.

## Running Tests

Tests use mock data only and **never** touch your real Apple Contacts:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Publishing to GitHub

See [PUBLISHING.md](PUBLISHING.md) for step-by-step instructions to initialize Git, verify no personal data is staged, and push to GitHub.

## License

MIT License — see [LICENSE](LICENSE).

## Uninstall

```bash
./uninstall.sh
```

By default, `~/.local_contact_cleaner/` (including backups) is preserved unless you explicitly confirm deleting it.
