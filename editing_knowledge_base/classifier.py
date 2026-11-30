"""Reel Content & Style Classifier.
Analyzes transcript text, speech velocity (WPM), question frequency,
and lexical semantics to classify the video into Macro-Styles.
"""

import os
import json
import re

class ReelClassifier:
    def __init__(self, styles_path=None):
        if styles_path is None:
            base_dir = os.path.dirname(os.path.abspath(__file__))
            styles_path = os.path.join(base_dir, "styles.json")
        self.styles_path = styles_path
        self.styles_catalog = self._load_styles()

    def _load_styles(self):
        try:
            with open(self.styles_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return {s["style_id"]: s for s in data.get("styles", [])}
        except Exception as e:
            print(f"Notice: Could not load styles.json: {e}")
            return {}

    def classify(self, transcript_words, video_duration=None):
        """Analyzes transcript words and returns style classification & metrics."""
        if not transcript_words:
            return {
                "primary_style": "cinematic_luxury",
                "secondary_style": "beat_synced",
                "confidence": 0.88,
                "metrics": {
                    "total_words": 0,
                    "wpm": 0.0,
                    "energy_level": "ambient_visual",
                    "speech_density": 0.0,
                    "duration_sec": video_duration if (video_duration and video_duration > 0) else 0.0
                }
            }

        total_words = len(transcript_words)
        start_t = transcript_words[0].get("start", 0.0)
        end_t = transcript_words[-1].get("end", start_t + 1.0)
        dur = video_duration if (video_duration and video_duration > 0) else max(0.001, end_t - start_t)

        wpm = (total_words / (dur / 60.0)) if dur > 0 else 0.0
        full_text = " ".join([w.get("word", "") for w in transcript_words]).lower()

        # Score style markers
        scores = {}
        for s_id in self.styles_catalog.keys():
            scores[s_id] = 1.0 # base prior

        # WPM Influences
        if wpm > 165:
            scores["high_retention_kinetic"] += 4.0
            scores["kinetic_typography"] += 3.0
            scores["contrarian_take"] += 2.0
            scores["clean_talking_head"] -= 1.5
            scores["cinematic_luxury"] -= 2.0
        elif wpm < 120:
            scores["cinematic_luxury"] += 4.0
            scores["storytelling_narrative"] += 3.0
            scores["podcast_interview"] += 2.5
            scores["high_retention_kinetic"] -= 3.0

        # Lexical Feature Matching
        keyword_weights = {
            "educational_explainer": [
                "explain", "concept", "system", "degree", "chart", "planet", "venus",
                "principle", "rule", "step", "first", "second", "example", "because",
                "therefore", "study", "research", "method", "lesson"
            ],
            "high_retention_kinetic": [
                "hack", "secret", "money", "dollar", "mistake", "stop", "never",
                "proven", "guarantee", "win", "rich", "fast", "insane", "viral"
            ],
            "storytelling_narrative": [
                "remember", "day", "felt", "night", "journey", "suddenly", "life",
                "began", "story", "whispered", "cried", "moment", "years ago"
            ],
            "cinematic_luxury": [
                "elegance", "art", "beauty", "aesthetic", "timeless", "luxury",
                "refined", "romantic", "grace", "charm", "noble", "wealth"
            ],
            "contrarian_take": [
                "wrong", "myth", "lie", "truth", "disagree", "actually", "foolish",
                "nobody tells you", "trap", "illusion"
            ],
            "podcast_interview": [
                "honestly", "yeah", "exactly", "i think", "agree", "conversation",
                "perspective", "relationship", "interview"
            ],
            "tutorial_step_by_step": [
                "how to", "step 1", "step 2", "click", "download", "tutorial",
                "setup", "install", "guide"
            ]
        }

        for s_id, keywords in keyword_weights.items():
            if s_id in scores:
                for kw in keywords:
                    # Match whole words or phrases using regex word boundaries
                    pattern = r'\b' + re.escape(kw) + r'\b'
                    if re.search(pattern, full_text):
                        scores[s_id] += 2.0

        # Sort ranked styles
        ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        primary = ranked[0][0]
        secondary = ranked[1][0] if len(ranked) > 1 and ranked[1][1] > 2.0 else None

        # Energy level classification
        if wpm >= 160:
            energy = "high_kinetic"
        elif wpm >= 125:
            energy = "balanced"
        else:
            energy = "deliberate"

        confidence = min(0.96, round(ranked[0][1] / (ranked[0][1] + 5.0), 2))

        return {
            "primary_style": primary,
            "secondary_style": secondary,
            "confidence": confidence,
            "ranked_scores": {k: round(v, 2) for k, v in ranked[:5]},
            "metrics": {
                "total_words": total_words,
                "duration_sec": round(dur, 2),
                "wpm": round(wpm, 1),
                "energy_level": energy,
                "speech_density": round(total_words / dur, 2)
            }
        }
