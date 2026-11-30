"""CapCut-Style Trending Subtitle Engine for Vertical Short-Form Video.
Enhanced with:
- Intelligent multi-line word wrapping with safe-zone constraint (max 880px line width)
- Center-aligned multi-line layout
- High-contrast active word badge rendering (e.g. MrBeast comic box)
- Multi-layer drop shadow and neon glow compositing
- 8 production-grade presets matching CapCut, Submagic, and OpusClip
"""

from __future__ import annotations

import os
import sys
import math
import re
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple
from PIL import Image, ImageDraw, ImageFont, ImageFilter

# ---------------------------------------------------------------------------
# Semantic Color Psychology Dictionary
# ---------------------------------------------------------------------------
SEMANTIC_COLOR_MAP = {
    # Warning / Danger / Mistake / Shock -> Flame Red
    "danger": "#EF4444", "truck": "#EF4444", "incoming": "#EF4444", "incoming!": "#EF4444",
    "stop": "#EF4444", "never": "#EF4444", "mistake": "#EF4444", "wrong": "#EF4444",
    "fail": "#EF4444", "lost": "#EF4444", "boss": "#EF4444", "risk": "#EF4444",
    "warning": "#EF4444", "worst": "#EF4444", "trap": "#EF4444", "crash": "#EF4444",
    "climax": "#EF4444", "deadly": "#EF4444", "horrible": "#EF4444",
    
    # Growth / Win / Money / Success -> Emerald Green
    "win": "#22C55E", "won": "#22C55E", "money": "#22C55E", "dollar": "#22C55E",
    "profit": "#22C55E", "best": "#22C55E", "survived": "#22C55E", "10/10": "#22C55E",
    "gain": "#22C55E", "growth": "#22C55E", "rich": "#22C55E", "cash": "#22C55E",
    "free": "#22C55E", "easy": "#22C55E", "million": "#22C55E", "success": "#22C55E",
    
    # Curiosity / Tech / Shortcut / Hack -> Electric Cyan
    "secret": "#00F5FF", "shortcut": "#00F5FF", "hack": "#00F5FF", "algorithm": "#00F5FF",
    "tech": "#00F5FF", "ai": "#00F5FF", "code": "#00F5FF", "future": "#00F5FF",
    "system": "#00F5FF", "method": "#00F5FF", "hidden": "#00F5FF", "smart": "#00F5FF",
    
    # Scenic / Travel / Mountain / Warmth -> Warm Amber Gold
    "rishikesh": "#FBBF24", "scenic": "#FBBF24", "peaceful": "#FBBF24", "luxury": "#FBBF24",
    "sunset": "#FBBF24", "golden": "#FBBF24", "mountain": "#FBBF24", "himalayas": "#FBBF24",
    "travel": "#FBBF24", "boys": "#FBBF24", "boys!": "#FBBF24", "bullet": "#FBBF24"
}

def resolve_semantic_color(word_text: str) -> Optional[str]:
    """Returns a psychological highlight color for a word if matched, else None."""
    # Strip non-alphanumeric except slash (for 10/10)
    clean = re.sub(r"[^\w/]", "", word_text.lower().strip())
    return SEMANTIC_COLOR_MAP.get(clean)

@dataclass
class WordTiming:
    text: str
    start: float
    end: float
    custom_color: Optional[str] = None

@dataclass
class SubtitleCard:
    words: List[WordTiming]
    start: float
    end: float

@dataclass
class CapCutTemplate:
    id: str
    name: str
    font_name: str
    font_size: int
    active_color: str
    inactive_color: str
    stroke_width: float = 0.0
    stroke_color: str = "#000000"
    shadow_offset: Tuple[int, int] = (0, 0)
    shadow_color: str = "rgba(0, 0, 0, 0.85)"
    glow_radius: int = 0
    glow_color: str = "#00F5FF"
    box_enabled: bool = False
    box_active_only: bool = False
    box_fill: str = "rgba(15, 15, 22, 0.80)"
    box_radius: int = 14
    box_padding: Tuple[int, int] = (18, 10)
    tilt_angle: float = 0.0
    pop_scale: float = 1.0
    animation_type: str = "none"
    vertical_pct: float = 76.0
    all_caps: bool = False

# ---------------------------------------------------------------------------
# Presets Catalog
# ---------------------------------------------------------------------------
TEMPLATES: Dict[str, CapCutTemplate] = {
    "capcut_hormozi_punch": CapCutTemplate(
        id="capcut_hormozi_punch",
        name="Hormozi Viral Punch",
        font_name="Montserrat-Bold.ttf",
        font_size=62,
        active_color="#FFE600",      # Electric Yellow
        inactive_color="#FFFFFF",    # Pure White
        stroke_width=4.5,
        stroke_color="#000000",
        shadow_offset=(5, 5),
        shadow_color="rgba(0, 0, 0, 0.90)",
        pop_scale=1.12,
        animation_type="pop",
        vertical_pct=75.0,
        all_caps=True
    ),
    "capcut_karaoke_glow": CapCutTemplate(
        id="capcut_karaoke_glow",
        name="Karaoke Progressive Glow",
        font_name="Montserrat-Bold.ttf",
        font_size=56,
        active_color="#FBBF24",      # Warm Amber Gold
        inactive_color="rgba(255, 255, 255, 0.45)", # Dim White
        stroke_width=3.0,
        stroke_color="#000000",
        shadow_offset=(3, 3),
        shadow_color="rgba(0, 0, 0, 0.75)",
        pop_scale=1.06,
        animation_type="progressive",
        vertical_pct=78.0,
        all_caps=False
    ),
    "capcut_minimal_pill": CapCutTemplate(
        id="capcut_minimal_pill",
        name="Minimal Aesthetic Pillbox",
        font_name="Inter-Bold.ttf",
        font_size=46,
        active_color="#FFFFFF",
        inactive_color="#D1D5DB",
        stroke_width=0.0,
        box_enabled=True,
        box_fill="rgba(15, 15, 22, 0.82)",
        box_radius=18,
        box_padding=(24, 12),
        animation_type="fade",
        vertical_pct=82.0,
        all_caps=False
    ),
    "capcut_cyberpunk_neon": CapCutTemplate(
        id="capcut_cyberpunk_neon",
        name="Cyberpunk Electric Neon",
        font_name="Poppins-Bold.ttf",
        font_size=58,
        active_color="#00F5FF",      # Electric Cyan
        inactive_color="#FFFFFF",
        stroke_width=2.5,
        stroke_color="#000000",
        glow_radius=16,
        glow_color="#00F5FF",
        animation_type="neon",
        vertical_pct=74.0,
        all_caps=True
    ),
    "capcut_mrbeast_popbox": CapCutTemplate(
        id="capcut_mrbeast_popbox",
        name="MrBeast Comic Pop-Box",
        font_name="Montserrat-Bold.ttf",
        font_size=60,
        active_color="#000000",
        inactive_color="#FFFFFF",
        stroke_width=4.5,
        stroke_color="#000000",
        shadow_offset=(6, 6),
        shadow_color="rgba(0, 0, 0, 0.95)",
        box_enabled=True,
        box_active_only=True,
        box_fill="#FFCC00",          # High-voltage Yellow Badge
        box_radius=12,
        box_padding=(16, 6),
        tilt_angle=-3.5,
        pop_scale=1.14,
        animation_type="spring",
        vertical_pct=72.0,
        all_caps=True
    ),
    "capcut_kinetic_bounce": CapCutTemplate(
        id="capcut_kinetic_bounce",
        name="Kinetic Spring Bounce",
        font_name="Poppins-Bold.ttf",
        font_size=56,
        active_color="#22C55E",      # Bright Emerald Green
        inactive_color="#FFFFFF",
        stroke_width=3.8,
        stroke_color="#000000",
        shadow_offset=(4, 4),
        shadow_color="rgba(0, 0, 0, 0.80)",
        pop_scale=1.16,
        animation_type="spring",
        vertical_pct=76.0,
        all_caps=False
    ),
    "capcut_cinematic_classic": CapCutTemplate(
        id="capcut_cinematic_classic",
        name="Cinematic Film Subtitle",
        font_name="BodoniModa.ttf",
        font_size=48,
        active_color="#FFDF00",      # Golden Sunburst
        inactive_color="#FFFFFF",
        stroke_width=2.0,
        stroke_color="#101010",
        shadow_offset=(2, 2),
        shadow_color="rgba(0, 0, 0, 0.80)",
        animation_type="progressive",
        vertical_pct=84.0,
        all_caps=False
    ),
    "capcut_typewriter": CapCutTemplate(
        id="capcut_typewriter",
        name="Vintage Monospace Typewriter",
        font_name="courbd.ttf",
        font_size=44,
        active_color="#FFFFFF",
        inactive_color="#E2E8F0",
        stroke_width=0.0,
        box_enabled=True,
        box_fill="rgba(10, 10, 15, 0.88)",
        box_radius=8,
        box_padding=(18, 10),
        animation_type="typewriter",
        vertical_pct=80.0,
        all_caps=False
    ),
    "hook_pov_adventure": CapCutTemplate(
        id="hook_pov_adventure",
        name="POV Immersive Adventure Hook",
        font_name="Montserrat-Bold.ttf",
        font_size=62,
        active_color="#FFE600",
        inactive_color="#FFFFFF",
        stroke_width=4.5,
        stroke_color="#000000",
        shadow_offset=(5, 5),
        shadow_color="rgba(0, 0, 0, 0.90)",
        box_enabled=True,
        box_active_only=True,
        box_fill="rgba(15, 15, 22, 0.85)",
        box_radius=14,
        box_padding=(18, 8),
        pop_scale=1.14,
        animation_type="pop",
        vertical_pct=74.0,
        all_caps=True
    ),
    "hook_contrarian_alert": CapCutTemplate(
        id="hook_contrarian_alert",
        name="Contrarian Pattern Interrupt Alert",
        font_name="Montserrat-Bold.ttf",
        font_size=66,
        active_color="#EF4444",      # High-Voltage Warning Red
        inactive_color="#FFFFFF",
        stroke_width=5.0,
        stroke_color="#000000",
        shadow_offset=(6, 6),
        shadow_color="rgba(0, 0, 0, 0.95)",
        pop_scale=1.18,
        animation_type="pop",
        vertical_pct=72.0,
        all_caps=True
    ),
    "hook_curiosity_gap": CapCutTemplate(
        id="hook_curiosity_gap",
        name="Curiosity Open-Loop Neon Glow",
        font_name="Poppins-Bold.ttf",
        font_size=58,
        active_color="#00F5FF",      # Electric Cyan
        inactive_color="rgba(255, 255, 255, 0.50)",
        stroke_width=3.0,
        stroke_color="#000000",
        glow_radius=18,
        glow_color="#00F5FF",
        animation_type="neon",
        vertical_pct=76.0,
        all_caps=False
    ),
    "hook_value_growth": CapCutTemplate(
        id="hook_value_growth",
        name="Value Drop & Growth Emerald Pop",
        font_name="Inter-Bold.ttf",
        font_size=60,
        active_color="#22C55E",      # Vivid Emerald Green
        inactive_color="#FFFFFF",
        stroke_width=4.0,
        stroke_color="#000000",
        shadow_offset=(4, 4),
        shadow_color="rgba(0, 0, 0, 0.85)",
        pop_scale=1.15,
        animation_type="spring",
        vertical_pct=75.0,
        all_caps=True
    )
}

# ---------------------------------------------------------------------------
# Engine Implementation
# ---------------------------------------------------------------------------
class CapCutSubtitleEngine:
    def __init__(self, template: CapCutTemplate | str, width: int = 1080, height: int = 1920):
        if isinstance(template, str):
            if template not in TEMPLATES:
                raise ValueError(f"Unknown template '{template}'. Available: {list(TEMPLATES.keys())}")
            self.template = TEMPLATES[template]
        else:
            self.template = template
            
        self.w = width
        self.h = height
        self.max_line_w = int(width * 0.82) # Safe-area width: 885px on 1080p
        self.font = self._resolve_font(self.template.font_name, self.template.font_size)
        self.font_pop = self._resolve_font(
            self.template.font_name, 
            int(self.template.font_size * max(1.0, self.template.pop_scale))
        )
        self._cache: Dict[str, Image.Image] = {}

    def _resolve_font(self, font_name: str, size: int) -> ImageFont.FreeTypeFont:
        candidates = [
            os.path.join("substile", "fonts", font_name),
            os.path.join("C:/Windows/Fonts", font_name),
            os.path.join("C:/Windows/Fonts", "arialbd.ttf"),
            os.path.join("C:/Windows/Fonts", "arial.ttf")
        ]
        for c in candidates:
            if os.path.exists(c):
                try:
                    return ImageFont.truetype(c, size)
                except Exception:
                    pass
        return ImageFont.load_default()

    def _parse_color(self, color_str: str) -> Tuple[int, int, int, int]:
        color_str = color_str.strip()
        if color_str.startswith("rgba"):
            parts = color_str.replace("rgba(", "").replace(")", "").split(",")
            r, g, b = int(parts[0]), int(parts[1]), int(parts[2])
            a = int(float(parts[3]) * 255) if float(parts[3]) <= 1.0 else int(parts[3])
            return (r, g, b, a)
        elif color_str.startswith("#"):
            hex_str = color_str.lstrip("#")
            if len(hex_str) == 6:
                r, g, b = tuple(int(hex_str[i:i+2], 16) for i in (0, 2, 4))
                return (r, g, b, 255)
            elif len(hex_str) == 8:
                r, g, b, a = tuple(int(hex_str[i:i+2], 16) for i in (0, 2, 4, 6))
                return (r, g, b, a)
        return (255, 255, 255, 255)

    def _layout_lines(self, card: SubtitleCard, active_word_idx: int) -> List[List[Tuple[int, str, int, int, ImageFont.FreeTypeFont]]]:
        """Splits words into wrapped lines fitting max_line_w, returning [(global_idx, text, w, h, font)]."""
        m_draw = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        space_w = m_draw.textbbox((0, 0), " ", font=self.font)[2]

        lines = []
        curr_line = []
        curr_line_w = 0

        for i, w in enumerate(card.words):
            cleaned = re.sub(r'[^\w\s\.,!?:;\-\'/\$€₹%#]', '', w.text).strip()
            if not cleaned:
                continue
            text = cleaned.upper() if self.template.all_caps else cleaned
            is_active = (i == active_word_idx)
            f_use = self.font_pop if (is_active and self.template.pop_scale > 1.0) else self.font
            bbox = m_draw.textbbox((0, 0), text, font=f_use)
            bw = bbox[2] - bbox[0]
            bh = bbox[3] - bbox[1]

            needed_w = bw if not curr_line else (space_w + bw)
            if curr_line and (curr_line_w + needed_w > self.max_line_w):
                lines.append(curr_line)
                curr_line = [(i, text, bw, bh, f_use)]
                curr_line_w = bw
            else:
                curr_line.append((i, text, bw, bh, f_use))
                curr_line_w += needed_w

        if curr_line:
            lines.append(curr_line)
        return lines

    def render_card(self, card: SubtitleCard, active_word_idx: int = -1, elapsed_in_word: float = 0.0) -> Image.Image:
        """Renders an RGBA card overlay with multi-line support."""
        cache_key = f"{card.start}_{card.end}_{active_word_idx}_{int(elapsed_in_word*10)}"
        if cache_key in self._cache:
            return self._cache[cache_key]

        im = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)

        lines = self._layout_lines(card, active_word_idx)
        if not lines:
            return im

        m_draw = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        space_w = m_draw.textbbox((0, 0), " ", font=self.font)[2]
        line_height = int(self.template.font_size * 1.35)
        total_block_h = len(lines) * line_height

        base_center_y = int(self.h * (self.template.vertical_pct / 100.0))
        start_y = base_center_y - (total_block_h // 2)

        # 1. Whole-Phrase Pillbox (if enabled and not active_only)
        if self.template.box_enabled and not self.template.box_active_only:
            pad_h, pad_v = self.template.box_padding
            box_fill = self._parse_color(self.template.box_fill)
            
            # Calculate bounding box of all lines
            max_w = 0
            for line in lines:
                lw = sum(item[2] for item in line) + (len(line) - 1) * space_w
                if lw > max_w:
                    max_w = lw
            
            bx0 = (self.w - max_w) // 2 - pad_h
            by0 = start_y - pad_v
            bx1 = (self.w + max_w) // 2 + pad_h
            by1 = start_y + total_block_h + pad_v
            draw.rounded_rectangle((bx0, by0, bx1, by1), radius=self.template.box_radius, fill=box_fill)

        # 2. Render each line
        for l_idx, line in enumerate(lines):
            line_y = start_y + (l_idx * line_height)
            line_w = sum(item[2] for item in line) + (len(line) - 1) * space_w
            curr_x = (self.w - line_w) // 2

            for (global_idx, text, bw, bh, f_use) in line:
                is_active = (global_idx == active_word_idx)

                # Active-only badge box (MrBeast Comic style)
                if self.template.box_enabled and self.template.box_active_only and is_active:
                    pad_h, pad_v = self.template.box_padding
                    box_fill = self._parse_color(self.template.box_fill)
                    bx0 = curr_x - pad_h
                    by0 = line_y - pad_v
                    bx1 = curr_x + bw + pad_h
                    by1 = line_y + bh + pad_v + 6
                    draw.rounded_rectangle(
                        (bx0, by0, bx1, by1),
                        radius=self.template.box_radius,
                        fill=box_fill
                    )

                # Color & stroke rules
                if is_active:
                    active_w_obj = card.words[global_idx] if global_idx < len(card.words) else None
                    if active_w_obj and active_w_obj.custom_color:
                        fill_col = self._parse_color(active_w_obj.custom_color)
                    else:
                        sem_col = resolve_semantic_color(text)
                        fill_col = self._parse_color(sem_col or self.template.active_color)

                    # When inside an active badge, don't drown black text in heavy black stroke
                    if self.template.box_active_only:
                        stroke_w = 0
                        stroke_col = None
                    else:
                        stroke_w = int(self.template.stroke_width)
                        stroke_col = self._parse_color(self.template.stroke_color) if stroke_w > 0 else None
                else:
                    fill_col = self._parse_color(self.template.inactive_color)
                    stroke_w = int(self.template.stroke_width)
                    stroke_col = self._parse_color(self.template.stroke_color) if stroke_w > 0 else None

                # Drop Shadow
                if self.template.shadow_offset != (0, 0):
                    sx, sy = self.template.shadow_offset
                    s_color = self._parse_color(self.template.shadow_color)
                    draw.text(
                        (curr_x + sx, line_y + sy),
                        text,
                        font=f_use,
                        fill=s_color,
                        stroke_width=stroke_w,
                        stroke_fill=s_color
                    )

                # Main Text Glyph
                draw.text(
                    (curr_x, line_y),
                    text,
                    font=f_use,
                    fill=fill_col,
                    stroke_width=stroke_w,
                    stroke_fill=stroke_col if stroke_w > 0 else None
                )

                # Neon Glow Multi-Pass Bloom
                if self.template.glow_radius > 0 and is_active:
                    glow_im = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
                    g_draw = ImageDraw.Draw(glow_im)
                    g_col = self._parse_color(self.template.glow_color)
                    g_draw.text((curr_x, line_y), text, font=f_use, fill=g_col)
                    blurred = glow_im.filter(ImageFilter.GaussianBlur(self.template.glow_radius))
                    im = Image.alpha_composite(blurred, im)
                    draw = ImageDraw.Draw(im)

                curr_x += bw + space_w

        # Dynamic Tilt
        if abs(self.template.tilt_angle) > 0.1:
            im = im.rotate(self.template.tilt_angle, resample=Image.BICUBIC, center=(self.w//2, base_center_y))

        self._cache[cache_key] = im
        return im

    def render_overlay_for_time(self, cards: List[SubtitleCard], current_time: float) -> Optional[Image.Image]:
        for card in cards:
            if card.start <= current_time <= card.end:
                active_idx = -1
                elapsed = 0.0
                for idx, w in enumerate(card.words):
                    if w.start <= current_time <= w.end:
                        active_idx = idx
                        elapsed = current_time - w.start
                        break
                    elif current_time > w.end:
                        active_idx = idx
                return self.render_card(card, active_idx, elapsed)
        return None

# ---------------------------------------------------------------------------
# Helper: Segment Word Grouping
# ---------------------------------------------------------------------------
def group_words_into_cards(words: List[WordTiming], max_words: int = 3, max_duration: float = 2.8) -> List[SubtitleCard]:
    cards = []
    curr_words = []
    
    for w in words:
        if not curr_words:
            curr_words.append(w)
            continue
            
        group_dur = w.end - curr_words[0].start
        word_count = len(curr_words)
        
        if word_count >= max_words or group_dur >= max_duration:
            cards.append(SubtitleCard(
                words=curr_words,
                start=curr_words[0].start,
                end=curr_words[-1].end + 0.15
            ))
            curr_words = [w]
        else:
            curr_words.append(w)
            
    if curr_words:
        cards.append(SubtitleCard(
            words=curr_words,
            start=curr_words[0].start,
            end=curr_words[-1].end + 0.15
        ))
        
    return cards
