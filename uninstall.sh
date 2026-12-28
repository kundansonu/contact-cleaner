#!/usr/bin/env bash
set -euo pipefail

APP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Uninstalling contact-cleaner..."

# Remove symlinks pointing to this install
for DIR in /opt/homebrew/bin /usr/local/bin "$HOME/.local/bin"; do
  LINK="$DIR/contact-cleaner"
  if [ -L "$LINK" ]; then
    TARGET="$(readlink "$LINK")"
    if [ "$TARGET" = "$APP_ROOT/contact-cleaner" ]; then
      rm -f "$LINK"
      echo "Removed symlink: $LINK"
    fi
  fi
done

if [ -f "$APP_ROOT/bin/contacts-bridge" ]; then
  rm -f "$APP_ROOT/bin/contacts-bridge"
  echo "Removed compiled bridge binary."
fi

if [ -d "$APP_ROOT/.venv" ]; then
  rm -rf "$APP_ROOT/.venv"
  echo "Removed Python virtual environment (.venv)."
fi

DATA_DIR="$HOME/.local_contact_cleaner"
if [ -d "$DATA_DIR" ]; then
  echo
  echo "Your reports and backups are still preserved at: $DATA_DIR"
  read -r -p "Do you also want to delete $DATA_DIR (including backups)? [y/N] " REPLY
  if [ "$REPLY" = "y" ] || [ "$REPLY" = "Y" ]; then
    rm -rf "$DATA_DIR"
    echo "Removed $DATA_DIR"
  else
    echo "Kept $DATA_DIR safe."
  fi
fi

echo "Uninstall complete."
