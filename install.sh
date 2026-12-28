#!/usr/bin/env bash
set -euo pipefail

APP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BRIDGE_SRC="$APP_ROOT/native/contacts_bridge.swift"
BRIDGE_OUT="$APP_ROOT/bin/contacts-bridge"
CLI_ENTRY="$APP_ROOT/contact-cleaner"

echo "Installing contact-cleaner..."
echo

# 1. Check macOS
if [ "$(uname -s)" != "Darwin" ]; then
  echo "Error: contact-cleaner requires macOS (uses Apple Contacts framework)." >&2
  exit 1
fi
echo "[1/6] macOS detected ($(sw_vers -productVersion))."

# 2. Check Python 3 and Swift compiler
if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 not found. Install Python 3.10+ (e.g., via Homebrew: brew install python)." >&2
  exit 1
fi
PY_OK="$(python3 -c 'import sys; print(1 if sys.version_info >= (3, 10) else 0)')"
if [ "$PY_OK" != "1" ]; then
  echo "Error: Python 3.10 or newer is required (found $(python3 --version))." >&2
  exit 1
fi
echo "[2/6] Python OK: $(python3 --version)"

if ! command -v swiftc >/dev/null 2>&1; then
  echo "Error: swiftc not found. Install Xcode Command Line Tools with:" >&2
  echo "  xcode-select --install" >&2
  exit 1
fi
echo "      Swift OK: $(swiftc --version | head -n 1)"

# 3. Check Ollama (never downloads models automatically)
echo "[3/6] Checking local Ollama..."
if command -v ollama >/dev/null 2>&1; then
  if OLLAMA_OUT="$(ollama list 2>&1)"; then
    echo "      Ollama is available:"
    echo "$OLLAMA_OUT" | sed 's/^/        /'
    if [ -n "${CONTACT_CLEANER_MODEL:-}" ]; then
      if echo "$OLLAMA_OUT" | awk 'NR>1 {print $1}' | grep -Fxq "$CONTACT_CLEANER_MODEL"; then
        echo "      Configured model '$CONTACT_CLEANER_MODEL' is installed."
      else
        echo "      Warning: CONTACT_CLEANER_MODEL='$CONTACT_CLEANER_MODEL' was not found in 'ollama list'."
        echo "      contact-cleaner will NOT download models automatically."
      fi
    fi
  else
    echo "      Note: Ollama CLI is installed, but daemon did not respond."
    echo "      Start Ollama locally if you want --ai assistance (or use --no-ai)."
  fi
else
  echo "      Note: Ollama not found. contact-cleaner still works fully with --no-ai."
fi

# 4. Compile native Swift Contacts bridge
echo "[4/6] Compiling native Apple Contacts bridge..."
mkdir -p "$APP_ROOT/bin"
swiftc -O "$BRIDGE_SRC" -o "$BRIDGE_OUT" \
  -framework Contacts -framework Foundation
chmod 755 "$BRIDGE_OUT"
echo "      Built $BRIDGE_OUT"

# 5. Install optional Python dependencies in local venv (graceful offline fallback)
echo "[5/6] Setting up Python environment..."
if [ ! -d "$APP_ROOT/.venv" ]; then
  python3 -m venv "$APP_ROOT/.venv"
fi
if [ -f "$APP_ROOT/requirements.txt" ]; then
  if "$APP_ROOT/.venv/bin/pip" install --quiet --disable-pip-version-check -r "$APP_ROOT/requirements.txt" 2>/dev/null; then
    echo "      Installed phonenumbers into .venv."
  else
    echo "      Note: Could not install optional 'phonenumbers' (offline or no index)."
    echo "      Using built-in country-aware phone normalizer fallback."
  fi
fi

# 6. Install executable symlink into PATH
echo "[6/6] Installing 'contact-cleaner' command..."
chmod 755 "$CLI_ENTRY"
INSTALL_BIN_DIR=""
if [ -d "/opt/homebrew/bin" ] && [ -w "/opt/homebrew/bin" ]; then
  INSTALL_BIN_DIR="/opt/homebrew/bin"
elif [ -d "/usr/local/bin" ] && [ -w "/usr/local/bin" ]; then
  INSTALL_BIN_DIR="/usr/local/bin"
else
  INSTALL_BIN_DIR="$HOME/.local/bin"
  mkdir -p "$INSTALL_BIN_DIR"
fi

TARGET_LINK="$INSTALL_BIN_DIR/contact-cleaner"
ln -sf "$CLI_ENTRY" "$TARGET_LINK"
echo "      Linked $TARGET_LINK -> $CLI_ENTRY"

# Create secure app data dir
mkdir -p "$HOME/.local_contact_cleaner/backups"
chmod 700 "$HOME/.local_contact_cleaner" "$HOME/.local_contact_cleaner/backups"

echo
echo "Installation complete!"
if [[ ":$PATH:" != *":$INSTALL_BIN_DIR:"* ]]; then
  echo
  echo "Add this line to your shell profile (~/.zshrc):"
  echo "  export PATH=\"$INSTALL_BIN_DIR:\$PATH\""
fi
echo
echo "Next steps:"
echo "  1. Check setup:          contact-cleaner status"
echo "  2. (Optional) Set model: contact-cleaner config --model llama3.2:3b"
echo "  3. Scan (read-only):     contact-cleaner scan"
echo "  4. Review duplicates:    contact-cleaner review"
echo "  5. Apply merges safely:  contact-cleaner merge --dry-run"
echo
echo "On first access, macOS may prompt for Contacts permission."
echo "If denied, enable Terminal (or iTerm/Warp/VS Code) in:"
echo "  System Settings -> Privacy & Security -> Contacts"
