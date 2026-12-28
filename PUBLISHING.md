# Publishing `contact-cleaner` to GitHub

Follow these steps to publish this clean, personal-info-free repository to GitHub.

## 1. Pre-flight check (already done, re-verify anytime)

Confirm no personal files, backups, reports, or compiled binaries will be committed:

```bash
cd contact-cleaner

# Optional: verify tests pass on mock data only
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

`.gitignore` automatically excludes:
- `.venv/` (Python virtual environment)
- `bin/` (compiled `contacts-bridge` binary)
- `__pycache__/` and `*.pyc`
- `.local_contact_cleaner/`, `*.vcf`, `report.json`, `report.csv`, `merge-report-*.json`, `state.json`, `config.json`
- `*.zip` and `.DS_Store`

## 2. Create a new empty repository on GitHub

1. Go to https://github.com/new
2. Repository name: `contact-cleaner`
3. Description: `Local, privacy-first macOS CLI to detect and safely merge duplicate Apple Contacts (with optional localhost Ollama AI).`
4. Choose **Public** or **Private**.
5. Do **NOT** check "Add a README file", ".gitignore", or "Choose a license" (they are already included).
6. Click **Create repository**.

## 3. Initialize Git and verify staged files

```bash
cd contact-cleaner
git init -b main
git add .
git status
```

Double-check the staged list contains **only** source code, docs, tests, `.gitignore`, `LICENSE`, `.github/workflows/tests.yml`, and `examples/mock_contacts.json`.

## 4. Commit and push

Replace `<YOUR_GITHUB_USERNAME>` with your GitHub username:

```bash
git commit -m "Initial release: local macOS contact-cleaner CLI"
git remote add origin https://github.com/<YOUR_GITHUB_USERNAME>/contact-cleaner.git
git push -u origin main
```

*(If you use SSH instead of HTTPS, use `git@github.com:<YOUR_GITHUB_USERNAME>/contact-cleaner.git`.)*

## 5. (Optional) Create a GitHub Release

1. Push a version tag:
   ```bash
   git tag -a v1.0.0 -m "v1.0.0"
   git push origin v1.0.0
   ```
2. On GitHub, go to **Releases → Draft a new release**, select tag `v1.0.0`, add release notes, and publish.

## 6. Recommended repository settings

- Under **Settings → General → Topics**, add: `macos`, `contacts`, `cli`, `ollama`, `privacy`, `swift`, `python`.
- The included GitHub Actions workflow (`.github/workflows/tests.yml`) runs automatically on macOS runners to verify:
  - shell script syntax (`bash -n`)
  - Swift `contacts-bridge` compilation
  - JXA fallback script syntax (`osacompile`)
  - Python compilation and all mock-only unit/integration tests
  - privacy grep audit (ensures no cloud AI SDKs or telemetry)

## Note about `LICENSE`

[LICENSE](LICENSE) uses `Copyright (c) 2026 contact-cleaner contributors`. Update that line to your preferred copyright holder name if you wish before publishing.
