"""One-time rename of the pre-rename vault file to deepfind.db."""

from __future__ import annotations

import sys
from pathlib import Path

from . import paths


def migrate_vault_filename() -> str | None:
    """Rename the pre-rename vault file to its current name.

    Returns the message to show the user, or None when there was nothing to do.
    """
    if paths.is_portable():
        return None
    new = paths.vault_db()
    old = paths.legacy_vault_db()

    if new.exists():
        return None
    if not old.exists():
        return None
    if any(old.with_name(old.name + suffix).exists() for suffix in
           ("-wal", "-shm", "-journal", ".app.lock")):
        return None

    try:
        old.rename(new)
    except OSError as exc:
        print(
            f"Warning: could not rename {old.name} to {new.name}: {exc}. "
            f"The vault is still readable under its old name.",
            file=sys.stderr,
        )
        return None
    return f"Kasa dosyasi {old.name} -> {new.name} olarak yeniden adlandirildi."


def default_vault_path() -> Path:
    """Use the existing vault even when the legacy filename must stay in place."""
    migrate_vault_filename()
    current = paths.vault_db()
    legacy = paths.legacy_vault_db()
    return legacy if not current.exists() and legacy.is_file() else current
