"""Central configuration constants for the subtitle generator."""
from __future__ import annotations

from pathlib import Path

# --- Paths -----------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
FONTS_DIR = BASE_DIR / "fonts"
TEMP_DIR = BASE_DIR / "temp"
OUTPUT_DIR = BASE_DIR / "output"
MODELS_DIR = BASE_DIR / "models"  # faster-whisper cache root (optional override)

for _d in (TEMP_DIR, OUTPUT_DIR, FONTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# --- Whisper ---------------------------------------------------------------
# ONLY large-v3 is supported. Maximum accuracy.
SUPPORTED_MODELS = ["large-v3"]
DEFAULT_MODEL = "large-v3"

# --- Speech Type -----------------------------------------------------------
SPEECH_TYPES = [
    "Hinglish / Hindi + English",
    "Hindi",
]
DEFAULT_SPEECH_TYPE = "Hinglish / Hindi + English"

# --- VAD -------------------------------------------------------------------
DEFAULT_VAD_FILTER = True

# --- Audio Chunking (silence-aware transcription) --------------------------
SILENCE_DB = -35              # FFmpeg silencedetect threshold
MIN_SILENCE_DURATION = 0.25   # minimum silence seconds to count as a boundary
MIN_CHUNK_SECONDS = 22.0
TARGET_CHUNK_SECONDS = 30.0
MAX_CHUNK_SECONDS = 36.0
FORCED_CUT_OVERLAP = 0.75     # overlap for forced (non-silence) cuts
MIN_FINAL_CHUNK_SECONDS = 15  # rebalance if last chunk < this
# Only chunk videos longer than this — shorter videos use single-pass
# (which has better accuracy because Whisper has full context).
CHUNK_THRESHOLD_SECONDS = 90.0

# --- Domain Vocabulary -----------------------------------------------------
# Default context prompt for astrology/Jyotish videos. Passed as initial_prompt
# to Whisper to improve recognition of domain-specific terms.
ASTROLOGY_CONTEXT = (
    "Shani, Saturn, Rahu, Ketu, Kundli, Jyotish, Grah, "
    "Nakshatra, Lagna, Rashi, Dasha, Mahadasha, "
    "Guru, Brihaspati, Mangal, Budh, Shukra, "
    "Surya, Chandra, karm, kaarak, kaal, samay, "
    "bhav, drishti, yog, phal, gochar"
)

# Preset context prompts for different video niches.
DOMAIN_CONTEXTS = {
    "None": "",
    "Astrology / Jyotish": ASTROLOGY_CONTEXT,
    "Marketing / Business": "Instagram, YouTube, marketing, digital, content, "
        "social media, brand, audience, engagement, reels, followers, "
        "strategy, campaign, SEO, analytics, conversion",
    "Technology / AI": "ChatGPT, AI, artificial intelligence, machine learning, "
        "OpenAI, GPT, technology, software, coding, programming, "
        "automation, API, data, algorithm",
    "Finance / Investing": "investment, stock market, mutual fund, SIP, "
        "portfolio, returns, risk, equity, debt, compound interest, "
        "financial planning, wealth, inflation",
}
DEFAULT_DOMAIN_CONTEXT = "None"

# --- Word Corrections ------------------------------------------------------
# Post-transcription corrections: fix words Whisper consistently misrecognizes.
# Applied AFTER Whisper transcription, BEFORE Romanization.
# Keys are case-insensitive matches on the raw Whisper word text.
WORD_CORRECTIONS = {
    # Romanized Hindi spelling fixes (applied after transliteration)
    "kaarak": "karak",
    "kaarak.": "karak.",
    "kaarak,": "karak,",
    "nyaay": "nyay",
    "nyaay.": "nyay.",
    "nyaay,": "nyay,",
    "niyaay": "nyay",
    "niyaay.": "nyay.",
    "niyaay,": "nyay,",
    "dheez": "Nyayadheesh",
    "pahalaa": "Pehla",
    "pahalaa,": "Pehla,",
    "doosaraa": "Doosra",
    "doosaraa,": "Doosra,",
    "rishti": "drishti",
    "rishti.": "drishti.",
    "donon": "dono",
    "donon.": "dono.",
    "itanee": "itni",
    "chotee": "chhoti",
    "chotee.": "chhoti.",
    "-chotee": "chhoti",
    "-chhoti": "chhoti",
    "cheez2on": "cheezon",
    "cheez2on.": "cheezon.",
    "cheez2on,": "cheezon,",
    "kahate": "kehte",
    "kahate.": "kehte.",
    "samajhate": "samajhte",
    "samajhate.": "samajhte.",
    "dekhe": "dekhe",  # correct already
    "jate": "jaate",   # Whisper sometimes drops the extra 'a'
    "jate.": "jaate.",
    "jate,": "jaate,",
    "daron": "daro",
    "daron.": "daro.",
    "mistik": "mystic",
    "churist": "tourist",
    "pholo": "follow",
    "pholo.": "follow.",
}


# --- Languages -------------------------------------------------------------
LANGUAGES = {
    "Auto Detect": None,
    "English": "en",
    "Hindi": "hi",
    "Spanish": "es",
    "French": "fr",
    "German": "de",
    "Portuguese": "pt",
    "Italian": "it",
    "Japanese": "ja",
    "Korean": "ko",
    "Chinese": "zh",
    "Arabic": "ar",
}
DEFAULT_LANGUAGE = "Auto Detect"

# --- Caption Output Mode ---------------------------------------------------
# Controls how transcribed text is rendered in the final video.
# "Auto / Original Script" = use whatever script Whisper returns
# "English" = force English transcription
# "Hindi — Devanagari" = force Hindi, keep Devanagari script
# "Hindi — Roman / Hinglish" = force Hindi, transliterate to Roman Hindi
CAPTION_OUTPUT_MODES = [
    "Auto / Original Script",
    "English",
    "Hindi — Devanagari",
    "Hindi — Roman / Hinglish",
]
DEFAULT_CAPTION_OUTPUT = "Auto / Original Script"

# --- Video -----------------------------------------------------------------
SUPPORTED_VIDEO_TYPES = [".mp4", ".mov", ".mkv", ".webm", ".avi"]
REFERENCE_WIDTH = 1080  # styling is scaled relative to this
REFERENCE_HEIGHT = 1920

# --- Captions --------------------------------------------------------------
MIN_WORDS_PER_CAPTION = 1
MAX_WORDS_PER_CAPTION = 6
DEFAULT_WORDS_PER_CAPTION = 3

MAX_CAPTION_DURATION = 7.0  # seconds, soft cap for a single caption group
MAX_CHARS_PER_LINE = 42  # soft cap; used by wrapping logic

# Tolerance so the active word stays highlighted across tiny Whisper gaps.
ACTIVE_WORD_TOLERANCE = 0.08  # seconds

# --- Defaults for styling --------------------------------------------------
DEFAULT_TEXT_COLOR = "#FFFFFF"
DEFAULT_HIGHLIGHT_COLOR = "#FF2DAA"
DEFAULT_ACTIVE_TEXT_COLOR = "#FFFFFF"
DEFAULT_STROKE_COLOR = "#000000"
DEFAULT_FONT_SIZE = 58
DEFAULT_STROKE_WIDTH = 2
DEFAULT_SHADOW_OFFSET = 4
DEFAULT_HIGHLIGHT_PADDING = 8
# Default font: Bodoni Moda — elegant Bodoni/Didot-style serif.
DEFAULT_FONT_PATH = "fonts/BodoniModa.ttf"
DEFAULT_VERTICAL_POSITION = 83  # percent — lower chest / lower-third
VERTICAL_POSITION_MIN = 65  # slider minimum
VERTICAL_POSITION_MAX = 90  # slider maximum (safe area for IG/TikTok/Reels UI)

# --- Output quality (FFmpeg CRF / preset) ----------------------------------
QUALITY_PRESETS = {
    "High": {"crf": "18", "preset": "medium"},
    "Balanced": {"crf": "21", "preset": "medium"},
    "Fast": {"crf": "23", "preset": "veryfast"},
}
DEFAULT_QUALITY = "Balanced"

# --- Style presets ---------------------------------------------------------
# Each preset overrides only the keys it cares about.
STYLE_PRESETS = {
    "Pink Highlight": {
        "text_color": "#FFFFFF",
        "highlight_color": "#FF2DAA",
        "active_text_color": "#FFFFFF",
        "stroke_width": 2,
        "stroke_color": "#000000",
        "shadow": True,
        "shadow_offset": 4,
        "rounded": True,
        "bold": True,
    },
    "Yellow Highlight": {
        "text_color": "#FFFFFF",
        "highlight_color": "#FFE600",
        "active_text_color": "#000000",
        "stroke_width": 2,
        "stroke_color": "#000000",
        "shadow": True,
        "shadow_offset": 4,
        "rounded": True,
        "bold": True,
    },
    "Minimal White": {
        "text_color": "#FFFFFF",
        "highlight_color": "#FFFFFF",
        "active_text_color": "#FF2DAA",
        "stroke_width": 0,
        "stroke_color": "#000000",
        "shadow": False,
        "shadow_offset": 0,
        "rounded": False,
        "bold": False,
    },
    "Bold Viral": {
        "text_color": "#FFFFFF",
        "highlight_color": "#00E5FF",
        "active_text_color": "#000000",
        "stroke_width": 6,
        "stroke_color": "#000000",
        "shadow": True,
        "shadow_offset": 6,
        "rounded": True,
        "bold": True,
    },
}
DEFAULT_STYLE_PRESET = "Pink Highlight"

CAPTION_POSITIONS = ["Top", "Upper Middle", "Center", "Lower Middle", "Bottom"]
DEFAULT_CAPTION_POSITION = "Lower Middle"
POSITION_PERCENT = {
    "Top": 10,
    "Upper Middle": 30,
    "Center": 50,
    "Lower Middle": 83,
    "Bottom": 90,
}

HORIZONTAL_ALIGNMENTS = ["Left", "Center", "Right"]
DEFAULT_HORIZONTAL_ALIGNMENT = "Center"

CAPITALIZATION_MODES = ["Original", "Sentence case", "Title Case", "ALL CAPS", "lowercase"]
DEFAULT_CAPITALIZATION = "Sentence case"

ANIMATION_MODES = ["None", "Pop", "Scale"]
DEFAULT_ANIMATION = "None"

CAPTION_BACKGROUNDS = ["None", "Semi-transparent box"]
DEFAULT_CAPTION_BACKGROUND = "None"

# --- Audio extraction ------------------------------------------------------
WHISPER_SAMPLE_RATE = 16000
