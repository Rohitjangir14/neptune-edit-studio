"""Devanagari → Roman Hindi (Hinglish) transliteration.

Uses the `indic-transliteration` library (Harvard-Kyoto scheme) as the primary
engine, then normalizes the output to colloquial Roman Hindi.

Pipeline:
  1. Common-word dictionary override (highest priority, for natural spellings)
  2. indic-transliteration HK scheme (Devanagari → ASCII)
  3. HK → colloquial Hinglish normalization (A→aa, I→ee, M→n, retroflex→dental)
  4. Latin/English words pass through untouched

Timestamps are NEVER touched — only `word.text` changes.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import List

from .transcription import WordTimestamp

log = logging.getLogger("substile.translit")

# ---------------------------------------------------------------------------
# Common-word dictionary: natural colloquial Roman Hindi spellings.
# These override the engine output for the most frequent words where
# mechanical transliteration would look unnatural.
# ---------------------------------------------------------------------------

COMMON_HINDI_ROMAN: dict[str, str] = {
    # Pronouns
    "आज": "aaj", "हम": "hum", "हमने": "humne", "यह": "yeh", "ये": "ye",
    "वह": "woh", "वो": "wo", "वे": "ve", "आप": "aap", "तुम": "tum",
    "तेरा": "tera", "तेरी": "teri", "मैं": "main", "मेरा": "mera",
    "मेरी": "meri", "मुझे": "mujhe", "मुझसे": "mujhse", "मुझको": "mujhko",
    "हमारे": "hamare", "हमारा": "hamara", "हमारी": "hamari",
    "उसका": "uska", "उसकी": "uski", "उनका": "unka", "उनकी": "unki",
    "मेरे": "mere", "तुम्हारा": "tumhara", "तुम्हारी": "tumhari",
    "तुम्हें": "tumhein", "उसे": "use", "उन्हें": "unhein", "उनको": "unko",
    "हमें": "humein", "किसी": "kisi", "अपना": "apna", "अपनी": "apni",
    "अपने": "apne", "खुद": "khud",
    # Verbs
    "है": "hai", "हैं": "hain", "था": "tha", "थी": "thi", "थे": "the",
    "हो": "ho", "होगा": "hoga", "होगी": "hogi", "कर": "kar",
    "करता": "karta", "करती": "karti", "करते": "karte", "करें": "karen",
    "करेंगे": "karenge", "किया": "kiya", "की": "ki", "दे": "de",
    "दिया": "diya", "देंगे": "denge", "देता": "deta", "देती": "deti",
    "ला": "la", "लाया": "laya", "लाकर": "lakar", "लेंगे": "lenge",
    "लेता": "leta", "लेती": "leti", "बोल": "bol", "बोला": "bola",
    "बोली": "boli", "जा": "ja", "जाता": "jata", "जाती": "jati",
    "जाते": "jate", "गया": "gaya", "गई": "gayi", "गए": "gaye",
    "आ": "aa", "आता": "aata", "आती": "aati", "आए": "aae",
    "कह": "kah", "कहा": "kaha", "कहता": "kehta", "कहती": "kehti",
    "समझ": "samajh", "समझा": "samjha", "समझे": "samjhe",
    "देख": "dekh", "देखा": "dekha", "देखता": "dekhta", "देखती": "dekhti",
    "सुन": "sun", "सुना": "suna", "सुनता": "sunta",
    "चाहिए": "chahiye", "चाहता": "chahta", "चाहती": "chahti",
    "चाहते": "chahte", "पकड़": "pakad", "पकड़ा": "pakda",
    "रख": "rakh", "रखा": "rakha", "रखता": "rakhta", "रखती": "rakhti",
    "चल": "chal", "चला": "chala", "चलता": "chalta", "चलती": "chalti",
    "रहा": "raha", "रही": "rahi", "रहे": "rahe", "रहता": "rahta",
    "रहती": "rahti", "रहते": "rahte", "सकता": "sakta", "सकती": "sakti",
    "सकते": "sakte", "पड़ता": "padta", "पड़ती": "padti", "पड़ते": "padte",
    "लगता": "lagta", "लगती": "lagti", "लगते": "lagte", "लगा": "laga",
    "लगी": "lagi", "लगे": "lage", "मिल": "mil", "मिला": "mila",
    "मिलता": "milta", "मिलती": "milti", "बन": "ban", "बना": "bana",
    "बनता": "banta", "बनती": "banti",
    # Infinitives and verbal nouns
    "आना": "aana", "जाना": "jaana", "करना": "karna", "देना": "dena",
    "लेना": "lena", "होना": "hona", "रहना": "rehna", "कहना": "kehna",
    "सुनना": "sunna", "देखना": "dekhna", "समझना": "samajhna",
    "बोलना": "bolna", "पकड़ना": "pakadna",
    "करने": "karne", "देने": "dene", "लेने": "lene", "होने": "hone",
    "जाने": "jaane", "आने": "aane", "रहने": "rehne", "कहने": "kehne",
    "सुनने": "sunne", "देखने": "dekhne", "समझने": "samajhne",
    "बोलने": "bolne", "करूंगा": "karunga", "करूँगी": "karungi",
    # Question words
    "क्या": "kya", "कैसे": "kaise", "कैसी": "kaisi", "क्यों": "kyun",
    "कहाँ": "kahan", "कब": "kab", "कौन": "kaun", "किस": "kis",
    "किसको": "kisko", "किससे": "kisse", "कितना": "kitna", "कितनी": "kitni",
    "कितने": "kitne",
    # Common adjectives/adverbs
    "बहुत": "bahut", "थोड़ा": "thoda", "थोड़ी": "thodi",
    "अच्छा": "achha", "अच्छी": "achhi", "अच्छे": "achhe",
    "बुरा": "bura", "बुरी": "buri", "बड़ा": "bada", "बड़ी": "badi",
    "बड़े": "bade", "छोटा": "chota", "छोटी": "choti",
    "सही": "sahi", "गलत": "galat", "सारा": "sara", "सारी": "sari",
    "सब": "sab", "अभी": "abhi", "फिर": "phir", "और": "aur",
    "लेकिन": "lekin", "पर": "par", "अगर": "agar", "तो": "to",
    "क्योंकि": "kyunki", "इसलिए": "isliye", "वैसे": "waise",
    "ज़रूर": "zaroor", "जरूर": "zaroor", "ठीक": "theek",
    # Time
    "कल": "kal", "सुबह": "subah", "शाम": "shaam", "रात": "raat",
    "दिन": "din", "घंटा": "ghanta", "घंटे": "ghante", "मिनट": "minute",
    "साल": "saal", "महीना": "mahina", "महीने": "mahine",
    "हफ्ता": "hafta", "हफ्ते": "hafte",
    # Place
    "यहाँ": "yahan", "वहाँ": "wahan", "घर": "ghar", "बाहर": "bahar",
    "अंदर": "andar", "ऊपर": "upar", "नीचे": "niche", "पास": "paas",
    "दूर": "door", "सामने": "saamne", "पीछे": "peeche",
    # Common nouns
    "आदमी": "aadmi", "औरत": "aurat", "बात": "baat", "बातें": "baatein",
    "काम": "kaam", "दिल": "dil", "दिमाग": "dimag", "पैसा": "paisa",
    "पैसे": "paise", "दुनिया": "duniya", "लोग": "log", "लोगों": "logon",
    "बारे": "baare", "में": "mein", "वाले": "wale", "वाली": "wali",
    "वाला": "wala", "वालों": "walon", "वीडियो": "video",
    # Particles and postpositions
    "ने": "ne", "को": "ko", "से": "se", "के": "ke", "का": "ka",
    "तक": "tak", "भी": "bhi", "ही": "hi", "भर": "bhar", "साथ": "saath",
    "लिए": "liye", "बाद": "baad", "पहले": "pehle",
    # Negation/affirmation
    "नहीं": "nahi", "नही": "nahi", "हाँ": "haan", "हां": "haan",
    "जी": "ji", "नमस्ते": "namaste", "धन्यवाद": "dhanyawad",
    "शुक्रिया": "shukriya", "माफ़": "maaf", "माफ़ी": "maafi",
    # Numbers
    "एक": "ek", "दो": "do", "तीन": "teen", "चार": "char",
    "पाँच": "paanch", "पांच": "paanch", "छह": "chhah", "सात": "saat",
    "आठ": "aath", "नौ": "nau", "दस": "das",
    # Common expressions
    "अरे": "are", "वाह": "wah", "शुरू": "shuru", "आखिर": "aakhir",
    "बीच": "beech", "तरह": "tarah", "जैसा": "jaisa", "जैसे": "jaise",
    "जैसी": "jaisi", "वैसा": "waisa", "वैसे": "waise", "वैसी": "waisi",
    "होता": "hota", "होती": "hoti", "होते": "hote",
    "वापस": "wapas", "कुछ": "kuch", "हर": "har", "कोई": "koi",
    "चाहे": "chahe", "वजह": "wajah", "खातिर": "khaatir",
    # More
    "इस": "is", "उस": "us", "इसको": "isko", "इसमें": "ismein",
    "उसमें": "usmein", "इसका": "iska", "इसकी": "iski",
    "जब": "jab", "तब": "tab", "जहाँ": "jahan", "जिस": "jis",
    "जिसको": "jisko", "जिससे": "jisse", "जितना": "jitna", "जितनी": "jitni",
    "अंत": "ant", "मुझपर": "mujhpar", "हमपर": "hampar",
    "आपको": "aapko", "आपसे": "aapse", "आपका": "aapka", "आपकी": "aapki",
    "आपने": "aapne", "सेट": "set", "गोंगें": "gongen",
    # Astrology / Jyotish domain terms — natural Roman spellings
    "शनि": "Shani", "शनी": "Shani",
    "राहु": "Rahu", "केतु": "Ketu",
    "कुंडली": "Kundli", "कुण्डली": "Kundli",
    "ज्योतिष": "Jyotish", "ज्योतिश": "Jyotish",
    "नक्षत्र": "Nakshatra",
    "लग्न": "Lagna", "राशि": "Rashi",
    "दशा": "Dasha", "महादशा": "Mahadasha",
    "गुरु": "Guru", "बृहस्पति": "Brihaspati",
    "मंगल": "Mangal", "बुध": "Budh", "शुक्र": "Shukra",
    "सूर्य": "Surya", "चंद्र": "Chandra", "चन्द्र": "Chandra",
    "ग्रह": "Grah", "ग्रहों": "Grahon",
    "कर्म": "karm", "कारक": "kaarak",
    "काल": "kaal", "समय": "samay",
    "फल": "phal", "फलित": "phalit",
    "योग": "yog", "दृष्टि": "drishti", "रिष्टी": "rishti",
    "भाव": "bhav", "भावों": "bhavon",
    "गोचर": "gochar",
    "अंतर्दशा": "Antardasha",
    "साढ़े": "saade", "साढे": "saade",
    "ढैया": "dhaiya", "डेढ़": "derh",
    "पंचांग": "Panchang",
}

# ---------------------------------------------------------------------------
# Devanagari detection
# ---------------------------------------------------------------------------

_DEV_RANGE = range(0x0900, 0x0980)


def contains_devanagari(text: str) -> bool:
    """True if the text contains any Devanagari characters."""
    return any(ord(ch) in _DEV_RANGE for ch in text)


# ---------------------------------------------------------------------------
# Domain normalization: fix common transliteration artifacts for known terms.
# Applied AFTER transliteration to catch cases where the engine produced
# a close-but-wrong spelling (e.g. "zanee" → "Shani").
# ---------------------------------------------------------------------------
DOMAIN_NORMALIZATION: dict[str, str] = {
    # Astrology terms — case-insensitive matching
    "zanee": "Shani", "zanī": "Shani", "sani": "Shani",
    "rahu": "Rahu", "ketu": "Ketu",
    "kundali": "Kundli", "kundali2": "Kundli",
    "jyotish": "Jyotish", "jyotis": "Jyotish",
    "nakshatra": "Nakshatra",
    "lagna": "Lagna", "rashi": "Rashi",
    "dasha": "Dasha", "mahadasha": "Mahadasha",
    "brihaspati": "Brihaspati",
    "mangal": "Mangal", "budh": "Budh", "shukra": "Shukra",
    "surya": "Surya", "chandra": "Chandra",
    "venus": "Venus", "saturn": "Saturn", "jupiter": "Jupiter", "mars": "Mars", "mercury": "Mercury",
    "moon": "Moon", "sun": "Sun",
    "atmakaraka": "Atmakaraka", "aatmakaarkaa": "Atmakaraka", "aatmakaark": "Atmakaraka",
    "aatmakaarka": "Atmakaraka", "atmakarka": "Atmakaraka", "aatmakaraka": "Atmakaraka",
    "grah": "Grah",
    # Romanized Hindi spelling fixes (common Whisper transliteration errors)
    "kaarak": "karak",
    "nyaay": "nyay",
    "dheez": "Nyayadheesh",
    "pahalaa": "Pehla",
    "doosaraa": "Doosra",
    "rishti": "drishti",
    "donon": "dono",
    "itanee": "itni",
    "chotee": "chhoti",
    "cheez2on": "cheezon",
    "kahate": "kehte",
    "samajhate": "samajhte",
}


def _apply_domain_normalization(text: str) -> str:
    """Apply domain-specific normalization to a transliterated word."""
    lower = text.lower().strip()
    if lower in DOMAIN_NORMALIZATION:
        return DOMAIN_NORMALIZATION[lower]
    return text


def _is_latin_word(word: str) -> bool:
    """True if the word is already (mostly) Latin/English — pass through."""
    letters = [c for c in word if c.isalpha()]
    if not letters:
        return True
    dev_count = sum(1 for c in letters if ord(c) in _DEV_RANGE)
    return dev_count == 0


# ---------------------------------------------------------------------------
# Engine: indic-transliteration (HK scheme) + normalization
# ---------------------------------------------------------------------------

_xlit_engine = None


def _get_engine():
    """Lazily import and cache the indic-transliteration engine."""
    global _xlit_engine
    if _xlit_engine is not None:
        return _xlit_engine
    try:
        from indic_transliteration import sanscript
        _xlit_engine = sanscript
        log.info("Loaded indic-transliteration engine (HK scheme)")
    except ImportError:
        log.warning("indic-transliteration not installed; using fallback")
        _xlit_engine = False
    return _xlit_engine


def _hk_to_hinglish(text: str) -> str:
    """Normalize Harvard-Kyoto output to colloquial Roman Hindi.

    HK uses uppercase for long vowels and retroflex consonants.
    We convert these to plain ASCII Hinglish conventions.
    """
    # Multi-char replacements first (order matters!)
    # Retroflex aspirated → dental aspirated
    text = text.replace("Sh", "sh")   # ṣ → s
    text = text.replace("Th", "th")   # ṭh → th
    text = text.replace("Dh", "dh")   # ḍh → dh
    text = text.replace("ch", "chh")  # HK "ch" = aspirated ch → "chh"
    text = text.replace("jh", "jhh")  # HK "jh" = aspirated jh → "jhh" (temp)

    # Single-char replacements
    text = text.replace("A", "aa")    # long ā
    text = text.replace("I", "ee")    # long ī
    text = text.replace("U", "oo")    # long ū
    text = text.replace("R", "ri")    # vocalic r
    text = text.replace("M", "n")     # anusvara ṃ
    text = text.replace("H", "h")     # visarga ḥ
    text = text.replace("T", "t")     # retroflex ṭ → dental t
    text = text.replace("D", "d")     # retroflex ḍ → dental d
    text = text.replace("N", "n")     # retroflex ṇ → dental n
    text = text.replace("G", "n")     # ṅ → n (nasal before velar)
    text = text.replace("J", "z")     # nukta j → z (ज़)
    text = text.replace("z", "z")     # keep z

    # Now fix the remaining "c" (unaspirated ch in HK) → "ch"
    text = text.replace("c", "ch")

    # Fix the temporary "jhh" → "jh"
    text = text.replace("jhh", "jh")

    # Remove trailing inherent "a" (schwa deletion)
    # In Devanagari, every consonant has an inherent "a". HK writes it.
    # In Hinglish, we drop it at word end: "baata" → "baat", "hama" → "ham"
    # But NOT "aa" (which is explicit long ā from "A" → "aa")
    if text.endswith("a") and not text.endswith("aa"):
        text = text[:-1]

    # Remove any remaining non-ASCII diacritics
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))

    # Clean up double letters that may result from replacements
    text = re.sub(r"nnn", "nn", text)  # triple n from M+N
    text = re.sub(r"hh+", "hh", text)  # collapse multiple h

    return text


def _transliterate_word_engine(word: str) -> str:
    """Transliterate a single Devanagari word using indic-transliteration HK."""
    engine = _get_engine()
    if engine is False:
        # Fallback: return as-is (shouldn't happen if deps installed)
        return word
    try:
        # Pre-process: replace Devanagari vowel signs that HK doesn't handle
        # ॉ (U+0949) = short O, used in words like फॉलो (follow)
        # Replace with ो (U+094B, long O) which HK handles
        clean_word = word.replace("\u0949", "\u094B")
        hk = engine.transliterate(clean_word, engine.DEVANAGARI, engine.HK)
        return _hk_to_hinglish(hk)
    except Exception as e:
        log.warning("Transliteration failed for %r: %s", word, e)
        return word


# ---------------------------------------------------------------------------
# Punctuation splitting
# ---------------------------------------------------------------------------

_PUNCT_CHARS = set('.,;:!?()[]{}"\'`~@#$%^&*+=/\\|<>-—–…।॥')


def _split_punctuation(word: str) -> tuple[str, str, str]:
    """Split a word into (leading_punct, core, trailing_punct).

    Preserves Devanagari combining marks (matras, anusvara) with the core.
    """
    # Also include Unicode punctuation/symbol categories
    punct = set(_PUNCT_CHARS)
    for ch in word:
        cat = unicodedata.category(ch)
        if cat.startswith("P") or cat.startswith("S"):
            punct.add(ch)

    start = 0
    while start < len(word) and word[start] in punct:
        start += 1
    end = len(word)
    while end > start and word[end - 1] in punct:
        end -= 1
    return word[:start], word[start:end], word[end:]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _convert_devanagari_punct(text: str) -> str:
    """Convert Devanagari punctuation to Latin equivalents.

    । (U+0964, danda)         → .
    ॥ (U+0965, double danda)  → ..
    ॰ (U+0970, abbreviation)  → .
    """
    return (
        text.replace("\u0964", ".")
            .replace("\u0965", "..")
            .replace("\u0970", ".")
    )


def romanize_word(word: str) -> str:
    """Romanize a single word. Latin/English words pass through unchanged.

    1. Split punctuation from core
    2. Latin/English pass-through
    3. Common-word dictionary override
    4. indic-transliteration HK → Hinglish normalization
    5. Domain normalization (astrology terms etc.)
    6. Convert any Devanagari punctuation to Latin
    """
    if not word:
        return word

    pre, core, post = _split_punctuation(word)
    if not core:
        # Even if no core, convert Devanagari punct in pre/post
        return _convert_devanagari_punct(word)

    # Latin/English pass-through
    if _is_latin_word(core):
        return _convert_devanagari_punct(pre) + core + _convert_devanagari_punct(post)

    # Dictionary override (check both with and without nukta normalization)
    if core in COMMON_HINDI_ROMAN:
        result = COMMON_HINDI_ROMAN[core]
        # Apply domain normalization to dictionary results too
        result = _apply_domain_normalization(result)
        return _convert_devanagari_punct(pre) + result + _convert_devanagari_punct(post)

    # Engine transliteration
    roman = _transliterate_word_engine(core)

    # Validate: no Devanagari should remain
    if contains_devanagari(roman):
        log.warning("Devanagari survived transliteration: %r -> %r", core, roman)
        # Last-resort: strip Devanagari chars
        roman = "".join(c for c in roman if ord(c) not in _DEV_RANGE)
        if not roman:
            roman = "?"

    # Apply domain normalization (e.g. "zanee" → "Shani")
    roman = _apply_domain_normalization(roman)

    return _convert_devanagari_punct(pre) + roman + _convert_devanagari_punct(post)


def romanize_hindi(text: str) -> str:
    """Romanize a full string of mixed Hindi/English text."""
    words = text.split()
    return " ".join(romanize_word(w) for w in words)


def romanize_words(words: List[WordTimestamp]) -> List[WordTimestamp]:
    """Romanize a list of WordTimestamp objects — preserves all timestamps.

    Only `word.text` changes; `word.start` and `word.end` are NEVER modified.
    """
    result: List[WordTimestamp] = []
    for w in words:
        new_text = romanize_word(w.text)
        result.append(WordTimestamp(text=new_text, start=w.start, end=w.end))
    return result


def validate_romanized(words: List[WordTimestamp]) -> bool:
    """Check that no Devanagari remains in the romanized word list.

    Returns True if clean, False if Devanagari was found.
    Logs warnings for any words that still contain Devanagari.
    """
    clean = True
    for w in words:
        if contains_devanagari(w.text):
            log.warning("Devanagari found in romanized word: %r (codepoints: %s)",
                        w.text, [hex(ord(c)) for c in w.text])
            clean = False
    return clean
