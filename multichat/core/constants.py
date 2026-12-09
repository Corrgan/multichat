# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Names, links and other constants shared across the app."""
from __future__ import annotations

APP_ID = "io.github.Corrgan.MultiChat"  # Wayland/Flatpak app ID – must match the name of the .desktop file
REPO_SLUG = "Corrgan/multichat"
REPO_URL = f"https://github.com/{REPO_SLUG}"
LOGIN_DOCS = f"{REPO_URL}/blob/main/docs/LOGIN.md"
AUTHOR_URL = "https://linktr.ee/corrgan"  # the author's socials, linked in About

BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"


def version_tuple(version: str) -> tuple[int, ...]:
    """'0.30' → (0, 30); anything unparsable counts as oldest."""
    try:
        return tuple(int(x) for x in version.strip().lstrip("v").split("."))
    except ValueError:
        return ()
