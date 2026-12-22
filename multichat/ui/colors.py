# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Name colours as the platforms send them, adjusted until they can be read."""
from __future__ import annotations

import colorsys
from functools import lru_cache

MIN_CONTRAST = 4.5  # WCAG AA for text of normal size


def _rgb(color: str) -> tuple[float, float, float]:
    return int(color[1:3], 16) / 255, int(color[3:5], 16) / 255, int(color[5:7], 16) / 255


def _luminance(color: str) -> float:
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in _rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio of two "#rrggbb" colours (1 … 21)."""
    low, high = sorted((_luminance(a), _luminance(b)))
    return (high + 0.05) / (low + 0.05)


@lru_cache(maxsize=4096)
def readable(color: str, background: str) -> str:
    """color ("#rrggbb"), or – if it can hardly be read on background – the same hue just light enough
    (on a light background: just dark enough)."""
    if contrast(color, background) >= MIN_CONTRAST:
        return color
    hue, lightness, saturation = colorsys.rgb_to_hls(*_rgb(color))
    far = 1.0 if contrast("#ffffff", background) >= contrast("#000000", background) else 0.0
    best, near = "#ffffff" if far else "#000000", lightness
    for _step in range(12):  # the smallest change of lightness that is enough
        middle = (near + far) / 2
        rgb = colorsys.hls_to_rgb(hue, middle, saturation)
        candidate = "#" + "".join(f"{round(c * 255):02x}" for c in rgb)
        if contrast(candidate, background) >= MIN_CONTRAST:
            best, far = candidate, middle
        else:
            near = middle
    return best
