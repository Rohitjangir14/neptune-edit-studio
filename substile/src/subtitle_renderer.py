"""Pillow-based subtitle overlay rendering with per-state caching.

For each CaptionGroup we compute the layout ONCE (word widths, spaces, total
width, centered start X, fixed per-word X coordinates) and then pre-render one
RGBA overlay per possible active-word state. During video rendering we just
composite the cached overlay whose active word matches the current timestamp.

This keeps words stationary while only the highlight moves, and avoids running
Pillow text measurement every frame.
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from typing import Dict, List, Tuple

from PIL import Image, ImageDraw, ImageFont

from . import config, utils
from .transcription import CaptionGroup, CaptionStyle, WordTimestamp

log = logging.getLogger("substile.renderer")


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------

@dataclass
class WordLayout:
    """Fixed geometry for a single word inside a caption line."""

    text: str
    x: int  # left edge of the word glyph box (relative to overlay origin)
    y: int  # top of the word glyph box
    width: int
    height: int
    ascent: int
    descent: int


@dataclass
class CaptionLayout:
    """Full layout for one CaptionGroup, including wrapped lines."""

    lines: List[List[WordLayout]]  # one entry per visual line
    total_width: int
    total_height: int
    origin_x: int  # where the overlay's content starts within the frame
    origin_y: int
    overlay_w: int
    overlay_h: int


def _load_font_at_size(style: CaptionStyle, scale: float, pt_size: float) -> ImageFont.FreeTypeFont:
    """Load a font with robust fallback and correct variable weight setting."""
    size = max(8, int(pt_size * scale))
    path = utils.resolve_font_with_fallback(style.font_path)
    target_weight = 700 if (style.bold or (style.font_weight and style.font_weight >= 600)) else (style.font_weight or 400)
    try:
        if path:
            font = ImageFont.truetype(path, size)
            try:
                font.set_variation_by_axes([target_weight])
            except Exception:
                pass
            return font
        return ImageFont.load_default()
    except Exception as e:
        log.warning("Font load failed (%s); trying system fallback", e)
        try:
            fb = utils.system_fallback_font()
            if fb:
                return ImageFont.truetype(fb, size)
        except Exception:
            pass
        return ImageFont.load_default()

def _load_font(style: CaptionStyle, scale: float) -> ImageFont.FreeTypeFont:
    return _load_font_at_size(style, scale, style.font_size)


def _measure(draw: ImageDraw.ImageDraw, font: ImageFont.FreeTypeFont, text: str) -> Tuple[int, int, int, int]:
    """Return (width, height, ascent, descent) for `text`."""
    try:
        bbox = draw.textbbox((0, 0), text, font=font, anchor="lt")
    except TypeError:
        # Older Pillow without anchor support.
        bbox = draw.textbbox((0, 0), text, font=font)
    left, top, right, bottom = bbox
    width = right - left
    height = bottom - top
    # ascent/descent via font metrics when available
    try:
        ascent, descent = font.getmetrics()
    except Exception:
        ascent, descent = -top, bottom
    return width, height, ascent, descent


# ---------------------------------------------------------------------------
# CaptionRenderer
# ---------------------------------------------------------------------------

class CaptionRenderer:
    """Builds layouts and cached RGBA overlays for a list of caption groups."""

    def __init__(
        self,
        groups: List[CaptionGroup],
        style: CaptionStyle,
        video_w: int,
        video_h: int,
    ) -> None:
        self.groups = groups
        self.style = style
        self.video_w = video_w
        self.video_h = video_h
        self.scale = utils.style_scale(video_w, video_h)

        self.font = _load_font(style, self.scale)
        self._space_w = self._measure_space_width()
        self._overlay_cache: Dict[int, List[Image.Image]] = {}
        self._layouts: Dict[int, CaptionLayout] = {}

        # Progressive Font Levels:
        # Line 0: normal base size
        # Line 1: +1 step/point bigger (+6pt scaled)
        # Line 2: +2 steps/points bigger (+12pt scaled)
        # Line k: +k steps/points bigger
        self.font_levels: Dict[int, ImageFont.FreeTypeFont] = {0: self.font}
        base_size = self.style.font_size
        step_pts = 6.0  # 6pt progression step per line level
        for lvl in range(1, 8):
            self.font_levels[lvl] = _load_font_at_size(self.style, self.scale, base_size + (lvl * step_pts))

        # Debug: log first caption group's text and codepoints
        if groups:
            first = groups[0]
            log.info("Caption render text: %r", first.text)
            for w in first.words[:5]:
                log.info("WORD text=%r codepoints=%s",
                         w.text, [hex(ord(c)) for c in w.text])

        self._build_all_layouts()

    # -- layout -------------------------------------------------------------

    def _measure_space_width(self) -> int:
        dummy = Image.new("RGBA", (10, 10))
        draw = ImageDraw.Draw(dummy)
        w, _, _, _ = _measure(draw, self.font, " ")
        return max(1, w)

    def _measure_word(self, draw: ImageDraw.ImageDraw, text: str) -> Tuple[int, int, int, int]:
        return _measure(draw, self.font, text)

    def _build_all_layouts(self) -> None:
        for idx, group in enumerate(self.groups):
            self._layouts[idx] = self._build_layout(group, idx)

    def _build_layout(self, group: CaptionGroup, group_idx: int = 0) -> CaptionLayout:
        """Compute wrapped, centered, fixed-position layout for one group.

        Key layout principles:
        - Progressive sizing: Designated golden words scale sequentially per line (line 0: base, line 1: +1 step, line 2: +2 steps, etc.).
        - Use exact font metrics to maintain baseline alignment across different font sizes.
        - Wrap into clean 2-3 words per line for multi-line card blocks.
        """
        draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))

        # Apply capitalization to display text.
        cap = self.style.capitalization
        if cap == "Sentence case":
            proper_nouns_set = {
                "atmakaraka", "venus", "shukra", "saturn", "shani", "jupiter", "guru",
                "brihaspati", "mars", "mangal", "mercury", "budh", "moon", "chandra",
                "sun", "surya", "rahu", "ketu", "kundli", "jyotish", "lagna", "rashi",
                "dasha", "mahadasha", "nakshatra", "instagram", "youtube", "tiktok"
            }
            words_text = []
            for i, w in enumerate(group.words):
                raw = w.text.strip()
                if not raw:
                    words_text.append(w.text)
                    continue

                m = re.match(r'^([^\w]*)([\w]+)([^\w]*)$', raw, re.UNICODE)
                if m:
                    pre, core, post = m.groups()
                else:
                    pre, core, post = "", raw, ""

                core_lower = core.lower()
                is_proper_noun = (core_lower in proper_nouns_set) or (core_lower == "i") or (core[:1].isupper() and len(core) > 1 and not core.isupper())

                if core_lower == "i":
                    core_formatted = "I"
                elif is_proper_noun:
                    core_formatted = core[:1].upper() + core[1:]
                elif i == 0:
                    core_formatted = core[:1].upper() + core[1:].lower()
                else:
                    core_formatted = core.lower()

                words_text.append(f"{pre}{core_formatted}{post}")
        else:
            words_text = [utils.apply_capitalization(w.text, cap) for w in group.words]

        # Initial wrap into lines based on base font measurements
        base_measured = []
        for t in words_text:
            w, h, a, d = self._measure_word(draw, t)
            base_measured.append((t, w, h, a, d))

        max_line_w = int(self.video_w * 0.58)
        max_words_per_line = 3
        space_w = self._space_w

        lines_words: List[List[str]] = []
        cur_line_words: List[str] = []
        cur_w = 0
        for item in base_measured:
            t, w, h, a, d = item
            add_w = w + (space_w if cur_line_words else 0)
            if cur_line_words and (cur_w + add_w > max_line_w or len(cur_line_words) >= max_words_per_line):
                lines_words.append(cur_line_words)
                cur_line_words = [t]
                cur_w = w
            else:
                cur_line_words.append(t)
                cur_w += add_w
        if cur_line_words:
            lines_words.append(cur_line_words)

        # Determine designated word per line and measure with progressive font levels
        lines_measured: List[List[Tuple[str, int, int, int, int, int]]] = []  # (text, w, h, a, d, font_lvl)
        for li_idx, line in enumerate(lines_words):
            n = len(line)
            if n <= 1:
                desig_wi = 0
            elif n == 2:
                step = (group_idx + li_idx) % 2
                desig_wi = 1 if step == 0 else 0
            else:
                step = (group_idx + li_idx) % 3
                if step == 0:
                    desig_wi = n - 1    # Last word
                elif step == 1:
                    desig_wi = n // 2   # Middle word
                else:
                    desig_wi = 0        # First word

            row_measured = []
            for wi, t in enumerate(line):
                if wi == desig_wi:
                    font_lvl = li_idx
                    w_font = self.font_levels.get(font_lvl, self.font)
                else:
                    font_lvl = 0
                    w_font = self.font
                w, h, a, d = _measure(draw, w_font, t)
                row_measured.append((t, w, h, a, d, font_lvl))
            lines_measured.append(row_measured)

        # Compute per-line geometry with baseline metrics
        line_widths = []
        line_heights = []
        line_ascents = []
        for line in lines_measured:
            lw = sum(w for (_, w, _, _, _, _) in line) + space_w * (len(line) - 1)
            line_widths.append(lw)
            max_a = max(a for (_, _, _, a, _, _) in line)
            max_d = max(d for (_, _, _, _, d, _) in line)
            line_ascents.append(max_a)
            line_heights.append(max_a + max_d)

        total_line_h = sum(line_heights)
        base_line_h = self.font.getmetrics()[0] + self.font.getmetrics()[1]
        line_gap = int(base_line_h * 0.22)
        total_h = total_line_h + line_gap * max(0, len(lines_measured) - 1)
        total_w = max(line_widths) if line_widths else 0

        # Position block within frame
        v_pct = self.style.position_percent
        block_top = int(self.video_h * v_pct / 100.0 - total_h / 2)
        min_top = int(self.video_h * 0.04)
        max_top = self.video_h - total_h - int(self.video_h * 0.04)
        block_top = max(min_top, min(block_top, max_top))

        halign = self.style.horizontal_alignment
        if halign == "Left":
            block_left = int(self.video_w * 0.06)
        elif halign == "Right":
            block_left = self.video_w - total_w - int(self.video_w * 0.06)
        else:
            block_left = int((self.video_w - total_w) / 2)

        # Build baseline-aligned WordLayouts
        word_layouts: List[List[WordLayout]] = []
        cur_y = block_top
        for li_idx, (line, lw, lh, l_ascent) in enumerate(zip(lines_measured, line_widths, line_heights, line_ascents)):
            if halign == "Left":
                line_x = block_left
            elif halign == "Right":
                line_x = block_left + (total_w - lw)
            else:
                line_x = block_left + (total_w - lw) // 2

            row: List[WordLayout] = []
            x = line_x
            baseline_y = cur_y + l_ascent
            for (t, w, h, a, d, font_lvl) in line:
                word_y = baseline_y - a
                row.append(WordLayout(
                    text=t, x=x, y=word_y, width=w, height=h,
                    ascent=a, descent=d,
                ))
                x += w + space_w
            word_layouts.append(row)
            cur_y += lh + line_gap

        return CaptionLayout(
            lines=word_layouts,
            total_width=total_w,
            total_height=total_h,
            origin_x=0,
            origin_y=0,
            overlay_w=self.video_w,
            overlay_h=self.video_h,
        )

    # -- overlay rendering --------------------------------------------------

    def _render_overlay(self, group_idx: int, active_word_global: int) -> Image.Image:
        """Render a full-frame RGBA overlay for one (group, active word) state."""
        layout = self._layouts[group_idx]
        group = self.groups[group_idx]
        img = Image.new("RGBA", (self.video_w, self.video_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Map global word index (within group) -> (line_idx, word_in_line_idx).
        flat: List[Tuple[int, int, WordLayout]] = []
        for li, line in enumerate(layout.lines):
            for wi, wl in enumerate(line):
                flat.append((li, wi, wl))
        if not flat:
            return img

        # Only draw background box if explicitly requested
        if self.style.caption_background in ["Semi-transparent box", "Box"]:
            pad_x = int(12 * self.scale)
            pad_y = int(5 * self.scale)
            radius = int(8 * self.scale)
            for line in layout.lines:
                if not line:
                    continue
                lx0 = min(wl.x for wl in line) - pad_x
                ly0 = min(wl.y for wl in line) - pad_y
                lx1 = max(wl.x + wl.width for wl in line) + pad_x
                ly1 = max(wl.y + wl.height for wl in line) + pad_y
                draw.rounded_rectangle(
                    [lx0, ly0, lx1, ly1],
                    radius=radius,
                    fill=(0, 0, 0, 110),
                )

        stroke_w = max(0, int(self.style.stroke_width * self.scale))
        stroke_rgb = utils.hex_to_rgb(self.style.stroke_color)
        text_rgb = utils.hex_to_rgb(self.style.text_color)
        active_text_rgb = utils.hex_to_rgb(self.style.active_text_color)

        # Determine flat index of the active word and its line.
        active_flat = -1
        active_line_idx = -1
        if 0 <= active_word_global < len(flat):
            active_flat = active_word_global
            active_line_idx = flat[active_flat][0]
        elif active_word_global == -1 or active_word_global >= len(flat):
            active_line_idx = len(layout.lines)

        # Determine the designated highlighted word index for each line following the sequence rule:
        line_designated_wi = {}
        for li_idx, line in enumerate(layout.lines):
            n = len(line)
            if n <= 1:
                line_designated_wi[li_idx] = 0
            elif n == 2:
                step = (group_idx + li_idx) % 2
                line_designated_wi[li_idx] = 1 if step == 0 else 0
            else:
                step = (group_idx + li_idx) % 3
                if step == 0:
                    line_designated_wi[li_idx] = n - 1    # Last word
                elif step == 1:
                    line_designated_wi[li_idx] = n // 2   # Middle word
                else:
                    line_designated_wi[li_idx] = 0        # First word

        for fi, (li, wi, wl) in enumerate(flat):
            is_active = (fi == active_flat)
            is_designated_word = (wi == line_designated_wi.get(li, len(layout.lines[li]) - 1))

            # Rule: One designated word per line remains highlighted following the progressive sequence!
            # Active word is also highlighted in gold while being spoken.
            is_highlighted = False
            if is_active:
                is_highlighted = True
            elif is_designated_word:
                if li < active_line_idx:
                    is_highlighted = True
                elif li == active_line_idx and active_flat >= 0 and wi <= flat[active_flat][1]:
                    is_highlighted = True
                elif active_word_global == -1:
                    is_highlighted = True

            # Use progressive font level for designated golden words (Line 0: normal, Line 1: +1 step, Line 2: +2 steps)
            if is_designated_word or (is_active and wi == line_designated_wi.get(li, 0)):
                draw_font = self.font_levels.get(li, self.font)
            elif is_active:
                draw_font = self.font_levels.get(li, self.font)
            else:
                draw_font = self.font

            color = active_text_rgb if is_highlighted else text_rgb
            self._draw_text(draw, (wl.x, wl.y), wl.text, font=draw_font, fill=color + (255,),
                            stroke_width=stroke_w, stroke_fill=stroke_rgb + (255,),
                            shadow=self.style.shadow, anchor="la")

        return img

    def _should_draw_highlight(self) -> bool:
        # Draw a colored highlight unless the style is "minimal" (highlight
        # color equals text color AND the active text color differs), which
        # signals a text-color-change style instead of a background.
        s = self.style
        if (s.highlight_color.lower() == s.text_color.lower()
                and s.active_text_color.lower() != s.text_color.lower()):
            return False
        return True

    def _draw_text(self, draw, xy, text, *, font, fill, stroke_width, stroke_fill, shadow, anchor):
        x, y = xy
        if shadow and self.style.shadow_offset > 0:
            off = max(1, int(self.style.shadow_offset * self.scale))
            draw.text((x + off, y + off), text, font=font, fill=(0, 0, 0, 200), anchor=anchor)
        try:
            draw.text(
                (x, y), text, font=font, fill=fill,
                stroke_width=stroke_width, stroke_fill=stroke_fill, anchor=anchor,
            )
        except TypeError:
            # Pillow without anchor/stroke support.
            draw.text((x, y), text, font=font, fill=fill)

        # Draw underline if enabled
        if self.style.underline:
            try:
                bbox = draw.textbbox((x, y), text, font=font, anchor=anchor,
                                     stroke_width=stroke_width)
                ux0 = bbox[0]
                uy0 = bbox[3] + max(2, int(2 * self.scale))
                ux1 = bbox[2]
                uy1 = uy0 + max(1, int(2 * self.scale))
                draw.rectangle([ux0, uy0, ux1, uy1], fill=fill)
            except Exception:
                pass

    # -- public API ---------------------------------------------------------

    def overlays_for_group(self, group_idx: int) -> List[Image.Image]:
        """Return cached overlays for every active-word state of a group."""
        if group_idx in self._overlay_cache:
            return self._overlay_cache[group_idx]
        group = self.groups[group_idx]
        n = len(group.words)
        overlays = [self._render_overlay(group_idx, i) for i in range(n)]
        # Also include a "no active word" state for tiny gaps (index -1 -> last entry).
        overlays.append(self._render_overlay(group_idx, -1))
        self._overlay_cache[group_idx] = overlays
        return overlays

    def active_word_index(self, group: CaptionGroup, t: float) -> int:
        """Return the index of the active word at time `t`, or -1 for none.

        During gaps between words within a group (e.g. a short pause),
        keep the LAST spoken word highlighted rather than showing no highlight.
        This prevents captions from appearing "frozen" with no pink highlight.
        """
        tol = config.ACTIVE_WORD_TOLERANCE
        best = -1
        best_gap = 1e9
        for i, w in enumerate(group.words):
            if w.start - tol <= t < w.end + tol:
                # Prefer the word whose interval contains t; tie-break by closest.
                gap = 0.0
                if t < w.start:
                    gap = w.start - t
                elif t >= w.end:
                    gap = t - w.end
                if gap < best_gap:
                    best_gap = gap
                    best = i
        if best >= 0:
            return best
        # No word's interval contains t. If t is past the first word's start,
        # keep the last word that has already been spoken highlighted.
        if t >= group.words[0].start - tol:
            for i in range(len(group.words) - 1, -1, -1):
                if t >= group.words[i].start - tol:
                    return i
        return -1

    def group_index_at(self, t: float) -> int:
        """Return the index of the caption group that should be visible at t.
        Bridges short pauses (< 0.6s) to eliminate annoying blank flickering gaps.
        """
        for i, g in enumerate(self.groups):
            next_start = self.groups[i+1].start if i + 1 < len(self.groups) else g.end + config.ACTIVE_WORD_TOLERANCE
            gap = next_start - g.end
            effective_end = next_start if (0.0 < gap <= 0.6) else g.end + config.ACTIVE_WORD_TOLERANCE
            if g.start <= t < effective_end:
                return i
        return -1

    def composite(self, frame_rgb: Image.Image, t: float) -> Image.Image:
        """Composite the correct cached overlay onto an RGB frame with subtle organic floating animation."""
        gi = self.group_index_at(t)
        if gi < 0:
            return frame_rgb.convert("RGBA")
        overlays = self.overlays_for_group(gi)
        group = self.groups[gi]
        ai = self.active_word_index(group, t)
        if ai < 0:
            overlay = overlays[-1]  # no-active state
        else:
            overlay = overlays[ai]

        if frame_rgb.mode != "RGBA":
            frame_rgb = frame_rgb.convert("RGBA")

        # Ultra-subtle micro-drift motion (~1.5px gentle slow float)
        float_dy = int(round(math.sin(t * 1.0) * 1.5))
        if float_dy != 0:
            shifted = Image.new("RGBA", (self.video_w, self.video_h), (0, 0, 0, 0))
            if float_dy > 0:
                shifted.paste(overlay.crop((0, 0, self.video_w, self.video_h - float_dy)), (0, float_dy))
            else:
                shifted.paste(overlay.crop((0, -float_dy, self.video_w, self.video_h)), (0, 0))
            return Image.alpha_composite(frame_rgb, shifted)

        return Image.alpha_composite(frame_rgb, overlay)
