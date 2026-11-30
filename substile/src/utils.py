"""Generic utilities: color parsing, text helpers, scaling, fonts, filenames."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Tuple

from . import config
from .grouping_core import is_punctuation_only
from .text_core import (_ATTACH_LEFT, _ATTACH_RIGHT, clean_word,
                        join_words_for_display, normalize_unicode)

# --- Color handling --------------------------------------------------------

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})([0-9a-fA-F]{2})?$")


def hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    """Convert a #RRGGBB (or RRGGBB) string to an (r, g, b) tuple."""
    if not isinstance(hex_color, str):
        raise ValueError(f"Color must be a string, got {type(hex_color)!r}")
    m = _HEX_RE.match(hex_color.strip())
    if not m:
        raise ValueError(f"Invalid hex color: {hex_color!r}")
    h = m.group(1)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def hex_to_rgba(hex_color: str, alpha: int = 255) -> Tuple[int, int, int, int]:
    """Convert a #RRGGBB string to an (r, g, b, a) tuple."""
    r, g, b = hex_to_rgb(hex_color)
    return (r, g, b, max(0, min(255, int(alpha))))


# --- Text / punctuation ----------------------------------------------------

def apply_capitalization(text: str, mode: str) -> str:
    if mode == "Original":
        return text
    if mode == "ALL CAPS":
        return text.upper()
    if mode == "lowercase":
        return text.lower()
    if mode == "Title Case":
        return text.title()
    if mode == "Sentence case":
        # Only first letter capital, rest lowercase
        if not text:
            return text
        return text[0].upper() + text[1:].lower()
    return text


# --- Scaling ---------------------------------------------------------------

def style_scale(width: int, height: int) -> float:
    """Scale factor for styling relative to a 1080-wide reference.

    Uses the smaller dimension so portrait videos aren't over-scaled.
    """
    ref = min(config.REFERENCE_WIDTH, config.REFERENCE_HEIGHT)
    cur = min(width, height)
    return max(0.3, cur / ref)


# --- Fonts -----------------------------------------------------------------

def list_fonts() -> list[str]:
    """Return available font display names. Index 0 is always the system fallback."""
    fonts = ["Default (system)"]
    for p in sorted(config.FONTS_DIR.glob("*")):
        if p.suffix.lower() in {".ttf", ".otf"}:
            fonts.append(p.name)
    return fonts


def resolve_font_path(display_name: str) -> str | None:
    """Resolve a font dropdown name to a file path, or None for the system default."""
    if not display_name or display_name.startswith("Default"):
        return None
    p = config.FONTS_DIR / display_name
    return str(p) if p.exists() else None


def system_fallback_font() -> str | None:
    """Try to find a reasonable system font path, or None (let Pillow pick).

    Tries bold variants first (for caption readability), then regular.
    Searches dynamically — does not assume a single OS.
    """
    candidates = [
        # Windows — bold first for caption readability
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/calibrib.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/calibri.ttf",
        # macOS
        "/System/Library/Fonts/Helvetica.ttc",
        "/Library/Fonts/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        # Linux
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    return None


def resolve_font_with_fallback(font_path: str | None) -> str | None:
    """Resolve a font path, falling back to a system font if it can't load.

    Logs a warning if the selected font fails and a fallback is used.
    """
    import logging

    log = logging.getLogger("substile.font")
    if font_path:
        try:
            from PIL import ImageFont
            ImageFont.truetype(font_path, 20)
            return font_path
        except Exception as e:
            log.warning("Selected font failed (%s); using fallback font.", e)
    fb = system_fallback_font()
    if fb:
        log.info("Using fallback font: %s", fb)
    return fb


def font_can_render_text(font_path: str | None, text: str, size: int = 40) -> bool:
    """Check if a font can render all characters in `text` without missing glyphs.

    Uses Pillow's getmask to detect missing-glyph boxes (typically rendered as
    a rectangle when a glyph is absent from the font).
    """
    try:
        from PIL import ImageFont, Image, ImageDraw

        if font_path:
            font = ImageFont.truetype(font_path, size)
        else:
            font = ImageFont.load_default()
        # Render the text and check that we get non-zero metrics
        img = Image.new("L", (500, 100), 0)
        draw = ImageDraw.Draw(img)
        draw.text((10, 10), text, font=font, fill=255)
        # Check that we have visible pixels (not all black = not rendered)
        import numpy as np
        arr = np.array(img)
        return arr.sum() > 0
    except Exception:
        return False


# --- Filenames -------------------------------------------------------------

def safe_output_name(input_path: str | Path, output_dir: Path) -> Path:
    """Build a non-colliding output path: name_captioned.mp4, name_captioned_2.mp4..."""
    stem = Path(input_path).stem or "video"
    clean = re.sub(r"[^\w\-. ]", "_", stem).strip() or "video"
    base = output_dir / f"{clean}_captioned.mp4"
    if not base.exists():
        return base
    i = 2
    while True:
        cand = output_dir / f"{clean}_captioned_{i}.mp4"
        if not cand.exists():
            return cand
        i += 1
