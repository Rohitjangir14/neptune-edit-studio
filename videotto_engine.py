"""Videotto AI Video Clipping & Motion Graphics Engine.
Codified from official Videotto documentation and platform architecture (videotto.com).

Modules:
1. AutoJumpCutAnalyzer: Silence removal (>0.7s), filler word removal, bad-take strikeout, timeline tightening stats.
2. ActiveSpeakerFraming: 16:9 to 9:16 reframing (single-speaker center/smooth tracking & stacked split-screen).
3. VideottoMotionCompositor: Big-Number reveals ($4T, 40%), kinetic highlighter sweeps, jump-cut HUD, and word-rise captions.
"""

from __future__ import annotations

import os
import math
from typing import List, Dict, Tuple, Optional
from PIL import Image, ImageDraw, ImageFont, ImageFilter

class AutoJumpCutAnalyzer:
    """Analyzes transcripts and timestamps to automate jump cuts, silence truncation, and bad-take removal."""

    def __init__(self, min_silence_sec: float = 0.7):
        self.min_silence_sec = min_silence_sec
        self.filler_words = {"uhm", "uh", "um", "ah", "er", "actually", "like"}

    def detect_silences(self, word_timings: List[Dict[str, any]]) -> List[Dict[str, any]]:
        """Identifies dead pauses exceeding the silence threshold."""
        silences = []
        for i in range(len(word_timings) - 1):
            curr_end = word_timings[i]["end"]
            next_start = word_timings[i + 1]["start"]
            gap = next_start - curr_end
            if gap >= self.min_silence_sec:
                silences.append({
                    "start": curr_end,
                    "end": next_start,
                    "duration": round(gap, 2),
                    "action": "cut"
                })
        return silences

    def detect_fillers(self, word_timings: List[Dict[str, any]]) -> List[Dict[str, any]]:
        """Identifies stuttering and filler word tokens."""
        fillers = []
        for w in word_timings:
            clean_word = w["word"].strip(".,!?-").lower()
            if clean_word in self.filler_words:
                fillers.append({
                    "word": w["word"],
                    "start": w["start"],
                    "end": w["end"],
                    "action": "remove"
                })
        return fillers

    def detect_bad_takes(self, transcript_segments: List[Dict[str, any]]) -> List[Dict[str, any]]:
        """Detects aborted sentences/repeated attempts (Take 1 vs Take 2), striking out Take 1."""
        bad_takes = []
        for i in range(len(transcript_segments) - 1):
            s1 = transcript_segments[i]["text"].strip().lower()
            s2 = transcript_segments[i + 1]["text"].strip().lower()
            # If two segments start with the exact same 2+ words, segment 1 is aborted Take 1
            w1 = s1.split()
            w2 = s2.split()
            if len(w1) >= 2 and len(w2) >= 2:
                if w1[:2] == w2[:2]:
                    bad_takes.append({
                        "take_1_idx": i,
                        "take_1_text": transcript_segments[i]["text"],
                        "take_2_text": transcript_segments[i + 1]["text"],
                        "start": transcript_segments[i]["start"],
                        "end": transcript_segments[i]["end"],
                        "action": "strike_take_1"
                    })
        return bad_takes

    def calculate_tightening(self, original_duration: float, cuts: List[Dict[str, any]]) -> Dict[str, any]:
        """Computes timeline tightening percentage and cuts count."""
        total_cut_duration = sum(c.get("duration", (c.get("end", 0) - c.get("start", 0))) for c in cuts)
        tightened_duration = max(0.1, original_duration - total_cut_duration)
        tightening_pct = min(60.0, max(0.0, (total_cut_duration / original_duration) * 100.0)) if original_duration > 0 else 0.0

        return {
            "original_duration": round(original_duration, 2),
            "tightened_duration": round(tightened_duration, 2),
            "total_cut_duration": round(total_cut_duration, 2),
            "tightening_pct": round(tightening_pct, 1),
            "cuts_count": len(cuts),
            "summary_tag": f"{len(cuts)} cuts · Spliced shut ({round(tightening_pct)}% tighter)"
        }


class ActiveSpeakerFraming:
    """Manages intelligent 16:9 to 9:16 reframing for podcasts and interviews."""

    def __init__(self, target_width: int = 1080, target_height: int = 1920):
        self.w = target_width
        self.h = target_height

    def compute_single_speaker_crop(
        self,
        source_width: int,
        source_height: int,
        speaker_center_x: float
    ) -> Tuple[int, int, int, int]:
        """Calculates 9:16 crop window (x, y, crop_w, crop_h) centered on active speaker."""
        crop_w = int(source_height * (9 / 16))
        half_w = crop_w // 2

        # Clamp crop_x within source frame
        crop_x = int(speaker_center_x - half_w)
        crop_x = max(0, min(crop_x, source_width - crop_w))
        crop_y = 0

        return crop_x, crop_y, crop_w, source_height

    def compute_stacked_split_screen(
        self,
        source_frame: Image.Image,
        host_center_x: int,
        guest_center_x: int
    ) -> Image.Image:
        """Stacks host on top and guest on bottom in vertical 9:16 format."""
        sw, sh = source_frame.size
        half_h = self.h // 2  # 960px each
        half_crop_w = int(sh * (self.w / half_h))

        # Host Crop (top half)
        hx = max(0, min(host_center_x - half_crop_w // 2, sw - half_crop_w))
        host_crop = source_frame.crop((hx, 0, hx + half_crop_w, sh)).resize((self.w, half_h), Image.Resampling.LANCZOS)

        # Guest Crop (bottom half)
        gx = max(0, min(guest_center_x - half_crop_w // 2, sw - half_crop_w))
        guest_crop = source_frame.crop((gx, 0, gx + half_crop_w, sh)).resize((self.w, half_h), Image.Resampling.LANCZOS)

        # Composite together
        out = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 255))
        out.paste(host_crop, (0, 0))
        out.paste(guest_crop, (0, half_h))

        # Minimal divider line
        d = ImageDraw.Draw(out)
        d.line([(0, half_h), (self.w, half_h)], fill=(120, 49, 237, 255), width=4)

        return out


class VideottoMotionCompositor:
    """Renders Videotto's signature motion graphics: Big-Number reveals, highlighter sweeps, and jump-cut HUD."""

    def __init__(self, width: int = 1080, height: int = 1920):
        self.w = width
        self.h = height

        # Brand Palettes
        self.c_purple = (120, 49, 237, 255)      # Videotto Signature Electric Purple
        self.c_emerald = (52, 211, 153, 255)     # Tightened Timeline Accent
        self.c_amber = (245, 203, 92, 255)       # Kinetic Highlighter Accent
        self.c_dark_bg = (13, 11, 26, 240)       # Glassmorphism Card Base

        # Fonts
        self.f_big_num = ImageFont.truetype("C:/Windows/Fonts/ariblk.ttf", 64)
        self.f_label = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 24)
        self.f_sub = ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", 26)
        self.f_hud_time = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 28)
        self.f_hud_pill = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 20)

    def render_big_number_card(self, metric: str, label: str, subtext: str = "") -> Image.Image:
        """Renders Videotto's Big-Number Reveal Card (e.g. '$4 Trillion | NVIDIA Market Cap')."""
        card_w, card_h = 560, 160
        card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(card)

        # Rounded container with purple glow border
        d.rounded_rectangle([(0, 0), (card_w, card_h)], radius=24, fill=self.c_dark_bg)
        d.rounded_rectangle([(0, 0), (card_w, card_h)], radius=24, outline=self.c_purple, width=2)

        # Top Accent Badge
        d.text((36, 26), label.upper(), font=self.f_label, fill=self.c_purple, anchor="lt")

        # Large Kinetic Number
        d.text((36, 60), metric, font=self.f_big_num, fill=(255, 255, 255, 255), anchor="lt")

        # Subtext if provided
        if subtext:
            d.text((card_w - 36, 110), subtext, font=self.f_sub, fill=(180, 180, 195, 255), anchor="rt")

        return card

    def render_highlighter_sweep(
        self,
        text: str,
        highlight_word: str,
        sweep_pct: float = 1.0
    ) -> Image.Image:
        """Draws kinetic highlighter sweep across emphasized thesis keyword."""
        f_text = ImageFont.truetype("C:/Windows/Fonts/ariblk.ttf", 38)
        d_dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))

        # Find position of highlight_word in text
        words = text.split()
        prefix = ""
        target = ""
        suffix = ""
        found = False

        for w in words:
            clean = w.strip(".,!?-").lower()
            if not found and clean == highlight_word.lower():
                target = w
                found = True
            elif not found:
                prefix += w + " "
            else:
                suffix += " " + w

        w_pref = d_dummy.textbbox((0, 0), prefix, font=f_text)[2] if prefix else 0
        w_targ = d_dummy.textbbox((0, 0), target, font=f_text)[2] if target else 0
        w_suff = d_dummy.textbbox((0, 0), suffix, font=f_text)[2] if suffix else 0
        tot_w = w_pref + w_targ + w_suff

        pad_x = 28
        box_w = tot_w + pad_x * 2
        box_h = 76

        im = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)

        # Draw dark translucent backdrop pill
        d.rounded_rectangle([(0, 0), (box_w, box_h)], radius=18, fill=(15, 12, 28, 220))

        # Draw highlighter sweep under target word
        if target:
            hl_x_start = pad_x + w_pref
            hl_w = int(w_targ * min(1.0, max(0.0, sweep_pct)))
            hl_y = 16
            d.rounded_rectangle(
                [(hl_x_start - 4, hl_y), (hl_x_start + hl_w + 4, hl_y + 44)],
                radius=8,
                fill=self.c_amber
            )

        # Draw text on top
        curr_x = pad_x
        text_y = box_h // 2
        if prefix:
            d.text((curr_x, text_y), prefix, font=f_text, fill=(255, 255, 255, 245), anchor="lm")
            curr_x += w_pref
        if target:
            # Dark text over amber highlight, white otherwise
            t_col = (20, 15, 5, 255) if sweep_pct > 0.5 else (255, 255, 255, 255)
            d.text((curr_x, text_y), target, font=f_text, fill=t_col, anchor="lm")
            curr_x += w_targ
        if suffix:
            d.text((curr_x, text_y), suffix, font=f_text, fill=(255, 255, 255, 245), anchor="lm")

        return im

    def render_jumpcut_hud(
        self,
        time_display: str = "0:14",
        tightening_tag: str = "38% tighter",
        summary_footer: str = "3 cuts · Spliced shut"
    ) -> Image.Image:
        """Renders the Videotto Jump Cut HUD banner with active cuts status."""
        hud_w, hud_h = 680, 104
        hud = Image.new("RGBA", (hud_w, hud_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(hud)

        # Container
        d.rounded_rectangle([(0, 0), (hud_w, hud_h)], radius=20, fill=self.c_dark_bg)
        d.rounded_rectangle([(0, 0), (hud_w, hud_h)], radius=20, outline=(120, 49, 237, 190), width=2)

        # Time display
        d.text((28, 30), time_display, font=self.f_hud_time, fill=self.c_emerald, anchor="lm")

        # Tightening pill
        pill_w, pill_h = 140, 32
        pill_x = 110
        d.rounded_rectangle([(pill_x, 14), (pill_x + pill_w, 14 + pill_h)], radius=12, fill=(16, 185, 129, 45))
        d.text((pill_x + pill_w // 2, 30), tightening_tag, font=self.f_hud_pill, fill=self.c_emerald, anchor="mm")

        # Mode toggles on right: "Silence · Stutter · Bad takes"
        mode_str = "Silence · Stutter · Bad takes"
        d.text((hud_w - 28, 30), mode_str, font=self.f_label, fill=(170, 170, 195, 255), anchor="rm")

        # Bottom summary line
        d.text((28, 74), summary_footer, font=self.f_sub, fill=(225, 225, 240, 230), anchor="lm")

        return hud
