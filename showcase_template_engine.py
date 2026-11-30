"""Production Showcase Template Engine ('Before vs After My Edit').
Codified from real-world Instagram Reel reference (@editedbyarif / @the_nicks_edit).
Features:
- Dual-Feed 3D Perspective Layout:
  * Main Card: Angled floating canvas (-3.5° tilt, rounded corners r=34, soft drop shadow)
  * Inset Card: Floating 'BEFORE' PIP on bottom-left (r=24) displaying raw unedited camera feed
- High-Contrast Studio Backdrop (Warm Champagne/Ivory with radial ambient light)
- Mixed Editorial Typography (Bold Sans-Serif + Italic Calligraphy Script)
- Speech-Gated Subtitle Cadence: Zero ghost subtitles on non-vocal audio segments.
"""

from __future__ import annotations

import os
import math
from typing import Optional, Tuple, List, Dict
from PIL import Image, ImageDraw, ImageFont, ImageFilter

class ShowcaseTemplateEngine:
    def __init__(
        self,
        width: int = 1080,
        height: int = 1920,
        creator_handle: str = "@raayasthra",
        cta_word: str = "EDIT",
        card_tilt_deg: float = -3.5
    ):
        self.w = width
        self.h = height
        self.handle = creator_handle
        self.cta = cta_word
        self.tilt = card_tilt_deg

        # Card geometry specifications
        self.after_w = 530
        self.after_h = 1020
        self.after_r = 34
        self.after_pos = (380, 440)

        self.before_w = 240
        self.before_h = 440
        self.before_r = 24
        self.before_pos = (125, 960)

        # Color Palette
        self.c_maroon = (110, 27, 36, 255)       # Primary display accent
        self.c_slate = (107, 114, 128, 255)      # Secondary instruction
        self.c_muted = (156, 163, 175, 255)      # Handle/watermark
        self.c_bg_base = (246, 241, 233, 255)    # Warm Ivory Studio Backdrop

        # Typography
        self.f_after = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 26)
        self.f_myedit = ImageFont.truetype("C:/Windows/Fonts/ariblk.ttf", 62)
        self.f_before = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 28)
        self.f_cta = ImageFont.truetype("C:/Windows/Fonts/ariblk.ttf", 54)
        self.f_subcta = ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", 28)
        self.f_handle = ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", 26)

        # Script font for mixed editorial typography
        script_path = "C:/Windows/Fonts/segoescb.ttf"
        if not os.path.exists(script_path):
            script_path = "C:/Windows/Fonts/georgiai.ttf"
        self.f_script = ImageFont.truetype(script_path, 32)
        self.f_sans_sub = ImageFont.truetype("C:/Windows/Fonts/ariblk.ttf", 26)

        # Pre-generate static backdrop and masks
        self._after_mask = self._create_rounded_mask(self.after_w, self.after_h, self.after_r)
        self._before_mask = self._create_rounded_mask(self.before_w, self.before_h, self.before_r)
        self._static_backdrop = self._build_static_backdrop()

    def _create_rounded_mask(self, w: int, h: int, radius: int) -> Image.Image:
        m = Image.new("L", (w, h), 0)
        ImageDraw.Draw(m).rounded_rectangle([(0, 0), (w, h)], radius=radius, fill=255)
        return m

    def _build_static_backdrop(self) -> Image.Image:
        """Pre-renders the high-definition studio backdrop with typography and pre-baked shadows."""
        base = Image.new("RGBA", (self.w, self.h), self.c_bg_base)

        # Ambient lighting flare at top-left
        light = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        ld = ImageDraw.Draw(light)
        ld.ellipse([(-150, -150), (750, 750)], fill=(255, 255, 255, 130))
        light = light.filter(ImageFilter.GaussianBlur(130))
        base = Image.alpha_composite(base, light)

        # Pre-bake AFTER card shadow
        s_pad = 60
        s_surf = Image.new("RGBA", (self.after_w + s_pad * 2, self.after_h + s_pad * 2), (0, 0, 0, 0))
        ImageDraw.Draw(s_surf).rounded_rectangle(
            [(s_pad, s_pad), (s_pad + self.after_w, s_pad + self.after_h)],
            radius=self.after_r,
            fill=(0, 0, 0, 110)
        )
        s_surf = s_surf.filter(ImageFilter.GaussianBlur(28))
        rot_shadow = s_surf.rotate(self.tilt, expand=True, resample=Image.BICUBIC)
        base.paste(rot_shadow, (self.after_pos[0] - s_pad, self.after_pos[1] - s_pad + 14), rot_shadow)

        # Pre-bake BEFORE card shadow
        b_pad = 40
        b_surf = Image.new("RGBA", (self.before_w + b_pad * 2, self.before_h + b_pad * 2), (0, 0, 0, 0))
        ImageDraw.Draw(b_surf).rounded_rectangle(
            [(b_pad, b_pad), (b_pad + self.before_w, b_pad + self.before_h)],
            radius=self.before_r,
            fill=(0, 0, 0, 85)
        )
        b_surf = b_surf.filter(ImageFilter.GaussianBlur(18))
        base.paste(b_surf, (self.before_pos[0] - b_pad, self.before_pos[1] - b_pad + 10), b_surf)

        # Static Typography
        td = ImageDraw.Draw(base)

        # Header
        head_x = self.after_pos[0] + 190
        td.text((head_x, self.after_pos[1] - 95), "AFTER", font=self.f_after, fill=self.c_maroon, anchor="mm")
        td.text((head_x, self.after_pos[1] - 46), "My Edit", font=self.f_myedit, fill=self.c_maroon, anchor="mm")

        # Before label
        before_center_x = self.before_pos[0] + self.before_w // 2
        td.text((before_center_x, self.before_pos[1] - 32), "BEFORE", font=self.f_before, fill=self.c_maroon, anchor="mm")

        # Footer Call to Action
        td.text((540, 1530), f'Comment "{self.cta}"', font=self.f_cta, fill=self.c_maroon, anchor="mm")
        td.text((540, 1585), "I'll send you the project file", font=self.f_subcta, fill=self.c_slate, anchor="mm")
        td.text((540, 1720), self.handle, font=self.f_handle, fill=self.c_muted, anchor="mm")

        return base

    def render_mixed_editorial_subtitle(
        self,
        prefix_sans: str,
        highlight_script: str,
        suffix_sans: str = "",
        max_card_width: int = 460
    ) -> Image.Image:
        """Renders an editorial pillbox with Sans-Serif + Calligraphy Script, dynamically sized."""
        m_draw = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        w1 = m_draw.textbbox((0, 0), prefix_sans + " ", font=self.f_sans_sub)[2] if prefix_sans else 0
        w2 = m_draw.textbbox((0, 0), highlight_script + " ", font=self.f_script)[2] if highlight_script else 0
        w3 = m_draw.textbbox((0, 0), suffix_sans, font=self.f_sans_sub)[2] if suffix_sans else 0
        tot_w = w1 + w2 + w3

        pad_x = 22
        pill_w = min(tot_w + pad_x * 2, max_card_width)
        pill_h = 58

        im = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)

        # White pillbox with subtle drop shadow
        d.rounded_rectangle([(0, 0), (pill_w, pill_h)], radius=16, fill=(255, 255, 255, 250))

        start_x = (pill_w - tot_w) // 2
        curr_x = start_x
        text_y = pill_h // 2

        if prefix_sans:
            d.text((curr_x, text_y), prefix_sans, font=self.f_sans_sub, fill=self.c_maroon, anchor="lm")
            curr_x += w1
        if highlight_script:
            d.text((curr_x, text_y - 2), highlight_script, font=self.f_script, fill=self.c_maroon, anchor="lm")
            curr_x += w2
        if suffix_sans:
            d.text((curr_x, text_y), suffix_sans, font=self.f_sans_sub, fill=self.c_maroon, anchor="lm")

        return im

    def render_feature_callout(self, label: str, value: str, max_card_width: int = 460) -> Image.Image:
        """Renders a clean modern technical edit badge (e.g. 'COLOR GRADE | PORTRA 400')."""
        f_lbl = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 18)
        f_val = ImageFont.truetype("C:/Windows/Fonts/ariblk.ttf", 24)
        m_draw = ImageDraw.Draw(Image.new("RGBA", (10, 10)))

        w_lbl = m_draw.textbbox((0, 0), label.upper() + "  |  ", font=f_lbl)[2]
        w_val = m_draw.textbbox((0, 0), value.upper(), font=f_val)[2]
        tot_w = w_lbl + w_val

        pad_x = 20
        pill_w = min(tot_w + pad_x * 2, max_card_width)
        pill_h = 52

        im = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([(0, 0), (pill_w, pill_h)], radius=14, fill=(255, 255, 255, 245))

        start_x = (pill_w - tot_w) // 2
        text_y = pill_h // 2

        d.text((start_x, text_y), label.upper() + "  |  ", font=f_lbl, fill=self.c_slate, anchor="lm")
        d.text((start_x + w_lbl, text_y), value.upper(), font=f_val, fill=self.c_maroon, anchor="lm")
        return im

    def compose_frame(
        self,
        before_frame: Image.Image,
        after_frame: Image.Image,
        subtitle_overlay: Optional[Image.Image] = None
    ) -> Image.Image:
        """Composites a single frame combining BEFORE PIP and 3D-angled AFTER card."""
        frame = self._static_backdrop.copy()

        # 1. Process AFTER card
        after_resized = after_frame.resize((self.after_w, self.after_h), Image.Resampling.LANCZOS).convert("RGBA")
        
        # Overlay subtitle directly onto after card canvas if provided
        if subtitle_overlay is not None:
            sub_w, sub_h = subtitle_overlay.size
            sub_x = (self.after_w - sub_w) // 2
            sub_y = int(self.after_h * 0.18) # Top quarter of card
            after_resized.paste(subtitle_overlay, (sub_x, sub_y), subtitle_overlay)

        # Apply rounded corner mask
        card_content = Image.new("RGBA", (self.after_w, self.after_h), (0, 0, 0, 0))
        card_content.paste(after_resized, (0, 0), self._after_mask)

        # Rotate card
        rot_card = card_content.rotate(self.tilt, expand=True, resample=Image.Resampling.BICUBIC)
        frame.paste(rot_card, self.after_pos, rot_card)

        # 2. Process BEFORE card
        before_resized = before_frame.resize((self.before_w, self.before_h), Image.Resampling.LANCZOS).convert("RGBA")
        before_card = Image.new("RGBA", (self.before_w, self.before_h), (0, 0, 0, 0))
        before_card.paste(before_resized, (0, 0), self._before_mask)

        frame.paste(before_card, self.before_pos, before_card)

        return frame
