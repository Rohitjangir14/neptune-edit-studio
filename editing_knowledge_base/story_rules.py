"""Neptune Story Intelligence Layer — Editorial Signals & Pure Story Rules.

Defines the EditorialSignal contract and five pure story rules:
- story.hook (Priority 850)
- story.key_statement (Priority 830)
- story.emotional_moment (Priority 840)
- story.section_transition (Priority 760)
- story.cta_ending (Priority 820)

Invariants:
1. Pure Editorial Understanding: Produces EditorialSignal objects only; never mutates
   project JSON, canonical timeline, history, or generates EditActions directly.
2. Honest Observation Availability: Unknown data (NOT_ANALYZED, UNSUPPORTED, FAILED)
   never silently becomes FALSE or fabricates false signals.
3. Microsecond Canonical Timing: Uses integer-microsecond time domains across all signals.
"""

from __future__ import annotations

import enum
import json
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field, model_validator


from core_contracts import EditorialSignal, ObservationState, SignalType


class StoryObservation(BaseModel):
    """Observation input payload for story analysis."""
    observation_type: str
    state: ObservationState
    data: Dict[str, Any] = Field(default_factory=dict)
    evidence: List[Dict[str, Any]] = Field(default_factory=list)


# ============================================================================
# 2. STORY CONTEXT & SENTENCE SEGMENTATION HELPER
# ============================================================================

class StorySentence(BaseModel):
    """Sentence or phrase segment derived from timestamped word observations."""
    text: str
    start_us: int
    end_us: int
    words: List[Dict[str, Any]] = Field(default_factory=list)
    index: int = 0


class StoryContext(BaseModel):
    """Input evaluation context for the story intelligence layer."""
    transcript_words: List[Dict[str, Any]] = Field(default_factory=list)
    observations: Dict[str, StoryObservation] = Field(default_factory=dict)
    duration_us: int = Field(ge=0, default=60_000_000)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    def get_sentences(self) -> List[StorySentence]:
        """Segments words into sentence/phrase units using punctuation and speech pauses."""
        if not self.transcript_words:
            return []

        sentences: List[StorySentence] = []
        cur_words: List[Dict[str, Any]] = []
        cur_start_us: Optional[int] = None
        s_idx = 0

        for i, w in enumerate(self.transcript_words):
            word_text = str(w.get("word", "")).strip()
            if not word_text:
                continue

            w_start = int(w.get("start_us", 0))
            w_end = int(w.get("end_us", w_start + 200_000))

            if cur_start_us is None:
                cur_start_us = w_start
            cur_words.append(w)

            # Check if this word ends a sentence
            is_punctuated_end = word_text.endswith((".", "?", "!"))
            
            # Check pause to next word
            has_long_pause = False
            if i + 1 < len(self.transcript_words):
                next_start = int(self.transcript_words[i + 1].get("start_us", w_end))
                if next_start - w_end > 450_000: # 450ms natural boundary pause
                    has_long_pause = True
            else:
                has_long_pause = True

            if is_punctuated_end or has_long_pause:
                combined_text = " ".join(str(item.get("word", "")).strip() for item in cur_words)
                s_end = cur_words[-1].get("end_us", w_end)
                sentences.append(StorySentence(
                    text=combined_text,
                    start_us=cur_start_us,
                    end_us=int(s_end),
                    words=cur_words,
                    index=s_idx
                ))
                s_idx += 1
                cur_words = []
                cur_start_us = None

        if cur_words and cur_start_us is not None:
            combined_text = " ".join(str(item.get("word", "")).strip() for item in cur_words)
            sentences.append(StorySentence(
                text=combined_text,
                start_us=cur_start_us,
                end_us=int(cur_words[-1].get("end_us", cur_start_us + 500_000)),
                words=cur_words,
                index=s_idx
            ))

        return sentences


# ============================================================================
# 3. STORY RULE METADATA & REGISTRY
# ============================================================================

class StoryRuleMetadata(BaseModel):
    rule_id: str
    version: str
    category: str
    priority: int
    required_observations: List[str]
    optional_observations: List[str]
    confidence_requirements: Dict[str, float]
    unknown_data_policy: str
    explanation_template: str
    supported_output_signal_types: List[str]
    tunable_thresholds: Dict[str, Any]


class StoryRuleRegistry:
    """Loads story rule definitions, parameters, and priorities from story_rules.json."""
    def __init__(self, path: Optional[Path] = None):
        cfg_path = path or (Path(__file__).with_name("story_rules.json"))
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.schema_version = raw["schema_version"]
        self.parameters = raw["parameters"]
        self.rules = {r["rule_id"]: StoryRuleMetadata.model_validate(r) for r in raw["rules"]}


class StoryReport(BaseModel):
    """Output report from StoryPipeline containing all derived editorial signals."""
    signals: List[EditorialSignal] = Field(default_factory=list)
    rule_evaluations: List[Dict[str, Any]] = Field(default_factory=list)


# ============================================================================
# 4. THE FIVE STORY RULES & STORY PIPELINE
# ============================================================================

class StoryPipeline:
    """Evaluates story intelligence rules against transcript and observations.
    
    Produces pure EditorialSignals without timeline mutations.
    """
    RULE_ORDER = (
        "story.hook",
        "story.emotional_moment",
        "story.key_statement",
        "story.cta_ending",
        "story.section_transition",
    )

    def __init__(self, registry: Optional[StoryRuleRegistry] = None):
        self.registry = registry or StoryRuleRegistry()

    def evaluate(self, context: StoryContext) -> StoryReport:
        """Executes all registered story rules and aggregates signals."""
        signals: List[EditorialSignal] = []
        evaluations: List[Dict[str, Any]] = []

        sentences = context.get_sentences()

        for rule_id in self.RULE_ORDER:
            meta = self.registry.rules.get(rule_id)
            if not meta:
                continue

            rule_signals, eval_info = self._evaluate_rule(rule_id, meta, context, sentences)
            signals.extend(rule_signals)
            evaluations.append(eval_info)

        # Sort signals chronologically by start timestamp
        signals.sort(key=lambda s: (s.start_us, -s.importance))
        return StoryReport(signals=signals, rule_evaluations=evaluations)

    def _evaluate_rule(
        self,
        rule_id: str,
        meta: StoryRuleMetadata,
        context: StoryContext,
        sentences: List[StorySentence]
    ) -> Tuple[List[EditorialSignal], Dict[str, Any]]:
        # Invariant: If transcript_words is required but unavailable or empty -> ABSTAIN
        if "transcript_words" in meta.required_observations:
            transcript_obs = context.observations.get("transcript_words")
            if transcript_obs and transcript_obs.state != ObservationState.AVAILABLE:
                return [], {
                    "rule_id": rule_id,
                    "status": "ABSTAIN",
                    "reason": f"transcript_words observation state is {transcript_obs.state.value}",
                    "observation_state": transcript_obs.state.value,
                }
            if not context.transcript_words or not sentences:
                return [], {
                    "rule_id": rule_id,
                    "status": "ABSTAIN",
                    "reason": "No spoken words / transcript sentences available in media",
                    "observation_state": transcript_obs.state.value if transcript_obs else "NOT_ANALYZED",
                }

        if rule_id == "story.hook":
            return self._eval_hook(meta, context, sentences)
        elif rule_id == "story.key_statement":
            return self._eval_key_statement(meta, context, sentences)
        elif rule_id == "story.emotional_moment":
            return self._eval_emotional_moment(meta, context, sentences)
        elif rule_id == "story.section_transition":
            return self._eval_section_transition(meta, context, sentences)
        elif rule_id == "story.cta_ending":
            return self._eval_cta_ending(meta, context, sentences)
        return [], {"rule_id": rule_id, "status": "unknown_rule"}

    # ------------------------------------------------------------------------
    # RULE 1: story.hook (Priority 850)
    # ------------------------------------------------------------------------
    def _eval_hook(
        self,
        meta: StoryRuleMetadata,
        context: StoryContext,
        sentences: List[StorySentence]
    ) -> Tuple[List[EditorialSignal], Dict[str, Any]]:
        signals: List[EditorialSignal] = []
        max_start_us = self.registry.parameters.get("hook_max_start_us", 15_000_000)
        max_ratio = self.registry.parameters.get("hook_max_start_ratio", 0.25)
        cutoff_us = min(max_start_us, int(context.duration_us * max_ratio)) if context.duration_us > 0 else max_start_us

        generic_intros = self.registry.parameters.get("generic_intro_phrases", [])
        question_starters = self.registry.parameters.get("question_starters", [])
        curiosity_phrases = self.registry.parameters.get("hook_curiosity_phrases", [])
        promise_phrases = self.registry.parameters.get("hook_promise_phrases", [])

        candidate_sentences = [s for s in sentences if s.start_us <= cutoff_us]
        if not candidate_sentences:
            return [], {"rule_id": meta.rule_id, "status": "no_opening_candidates"}

        for sent in candidate_sentences:
            text_lower = sent.text.lower().strip()
            clean_text = re.sub(r'[^\w\s]', '', text_lower)

            # 1. Check if this is merely a generic greeting without a hook
            is_generic = any(intro in text_lower for intro in generic_intros)

            # 2. Check for hook indicators
            hook_type = None
            matched_cue = None
            conf = 0.0

            # A. Question Hook
            if sent.text.endswith("?") or any(clean_text.startswith(q) for q in question_starters):
                hook_type = "question"
                matched_cue = next((q for q in question_starters if clean_text.startswith(q)), "?")
                conf = 0.92

            # B. Promise Hook
            if not hook_type:
                for promise in promise_phrases:
                    if promise in text_lower:
                        hook_type = "promise"
                        matched_cue = promise
                        conf = 0.90
                        break

            # C. Curiosity / Strong Claim Hook
            if not hook_type:
                for cur in curiosity_phrases:
                    if cur in text_lower:
                        hook_type = "curiosity_gap"
                        matched_cue = cur
                        conf = 0.88
                        break

            # D. Problem statement Hook
            if not hook_type and ("problem" in text_lower or "mistake" in text_lower or "struggling" in text_lower):
                hook_type = "problem"
                matched_cue = "problem_statement"
                conf = 0.85

            # If it's a generic greeting and has NO hook cue, reject it firmly
            if is_generic and not hook_type:
                continue

            # If hook cue exists
            if hook_type and conf >= meta.confidence_requirements.get("min_confidence", 0.70):
                # Importance is higher for strong openings
                imp = 0.94 if hook_type in ("question", "promise", "curiosity_gap") else 0.88
                signals.append(EditorialSignal(
                    signal_type=SignalType.HOOK,
                    start_us=sent.start_us,
                    end_us=sent.end_us,
                    confidence=conf,
                    importance=imp,
                    source_rule=meta.rule_id,
                    evidence=[{
                        "hook_type": hook_type,
                        "matched_cue": matched_cue,
                        "sentence_text": sent.text,
                        "timeline_start_sec": sent.start_us / 1_000_000.0,
                    }],
                    metadata={"hook_type": hook_type, "cue": matched_cue},
                    provenance={"rule_id": meta.rule_id, "priority": meta.priority}
                ))
                # Typically, only the primary opening hook is emitted
                break

        return signals, {"rule_id": meta.rule_id, "signals_count": len(signals)}

    # ------------------------------------------------------------------------
    # RULE 2: story.key_statement (Priority 830)
    # ------------------------------------------------------------------------
    def _eval_key_statement(
        self,
        meta: StoryRuleMetadata,
        context: StoryContext,
        sentences: List[StorySentence]
    ) -> Tuple[List[EditorialSignal], Dict[str, Any]]:
        signals: List[EditorialSignal] = []
        trigger_phrases = self.registry.parameters.get("key_statement_phrases", [])

        for sent in sentences:
            text_lower = sent.text.lower()
            clean_text = re.sub(r'[^\w\s]', '', text_lower)
            matched_cue = None
            conf = 0.0

            # 1. Deterministic takeaway phrases
            for phrase in trigger_phrases:
                if phrase in text_lower:
                    matched_cue = phrase
                    conf = 0.88
                    break

            # 2. Number handling: Do not classify every number casually as key statement!
            # Only classify numbers when paired with critical statistics, rule counts, or critical flag
            has_critical_number = False
            if not matched_cue:
                # Check for explicit observation flag
                for w in sent.words:
                    if w.get("critical_number") is True:
                        has_critical_number = True
                        matched_cue = f"critical_number:{w.get('word')}"
                        conf = 0.86
                        break

                # Check statistical / quantitative percentage or metric takeaways
                if not has_critical_number and ("percent" in text_lower or "%" in text_lower):
                    if any(metric in text_lower for metric in ("increase", "decrease", "growth", "revenue", "saved", "lost", "fail", "succeed")):
                        matched_cue = "statistical_takeaway"
                        conf = 0.84

            if matched_cue and conf >= meta.confidence_requirements.get("min_confidence", 0.75):
                signals.append(EditorialSignal(
                    signal_type=SignalType.KEY_STATEMENT,
                    start_us=sent.start_us,
                    end_us=sent.end_us,
                    confidence=conf,
                    importance=0.88,
                    source_rule=meta.rule_id,
                    evidence=[{
                        "matched_cue": matched_cue,
                        "sentence_text": sent.text,
                        "start_sec": sent.start_us / 1_000_000.0,
                    }],
                    metadata={"matched_cue": matched_cue, "sentence": sent.text},
                    provenance={"rule_id": meta.rule_id, "priority": meta.priority}
                ))

        return signals, {"rule_id": meta.rule_id, "signals_count": len(signals)}

    # ------------------------------------------------------------------------
    # RULE 3: story.emotional_moment (Priority 840)
    # ------------------------------------------------------------------------
    def _eval_emotional_moment(
        self,
        meta: StoryRuleMetadata,
        context: StoryContext,
        sentences: List[StorySentence]
    ) -> Tuple[List[EditorialSignal], Dict[str, Any]]:
        """Evaluates emotional delivery using only actual available observations.
        
        CRITICAL: If emotion analysis has not been run or is NOT_ANALYZED,
        status remains NOT_ANALYZED; no false or fabricated signals are emitted.
        """
        signals: List[EditorialSignal] = []

        obs = context.observations.get("emotion_analysis")
        if not obs:
            # Check secondary emotional observations
            obs = context.observations.get("voice_energy") or context.observations.get("facial_emotion")

        if not obs:
            return [], {
                "rule_id": meta.rule_id,
                "status": ObservationState.NOT_ANALYZED.value,
                "reason": "Emotion analysis has not been run."
            }

        if obs.state != ObservationState.AVAILABLE:
            # Unknown observation must remain unknown, NOT fabricated as false
            return [], {
                "rule_id": meta.rule_id,
                "status": obs.state.value,
                "reason": f"Emotion observation is {obs.state.value}."
            }

        # Observation is AVAILABLE: evaluate explicit intervals or moments
        moments = obs.data.get("moments") or obs.data.get("intervals") or []
        if isinstance(obs.data.get("emotion"), str) and "start_us" in obs.data:
            moments = [obs.data]

        for m in moments:
            start_us = int(m.get("start_us", 0))
            end_us = int(m.get("end_us", start_us + 1_000_000))
            emotion = str(m.get("emotion", "reflective")).lower()
            intensity = float(m.get("intensity", 0.75))
            conf = float(m.get("confidence", 0.80))

            if conf >= meta.confidence_requirements.get("min_confidence", 0.65):
                signals.append(EditorialSignal(
                    signal_type=SignalType.EMOTIONAL_MOMENT,
                    start_us=start_us,
                    end_us=end_us,
                    confidence=conf,
                    importance=min(1.0, 0.70 + (intensity * 0.25)),
                    source_rule=meta.rule_id,
                    observation_status=ObservationState.AVAILABLE,
                    evidence=[{
                        "emotion": emotion,
                        "intensity": intensity,
                        "confidence": conf,
                        "raw_data": m
                    }],
                    metadata={"emotion": emotion, "intensity": intensity},
                    provenance={"rule_id": meta.rule_id, "priority": meta.priority}
                ))

        return signals, {"rule_id": meta.rule_id, "signals_count": len(signals), "status": ObservationState.AVAILABLE.value}

    # ------------------------------------------------------------------------
    # RULE 4: story.section_transition (Priority 760)
    # ------------------------------------------------------------------------
    def _eval_section_transition(
        self,
        meta: StoryRuleMetadata,
        context: StoryContext,
        sentences: List[StorySentence]
    ) -> Tuple[List[EditorialSignal], Dict[str, Any]]:
        """Detects meaningful topic or section changes.
        
        CRITICAL: Does NOT classify purely because a trigger word occurs casually (e.g. 'now').
        Combines discourse cues with sentence-initial positioning and structural shifts.
        """
        signals: List[EditorialSignal] = []
        transition_cues = self.registry.parameters.get("section_transition_cues", [])

        # Check if topic segment observation is available
        topic_obs = context.observations.get("topic_segments")
        has_topic_analysis = topic_obs and topic_obs.state == ObservationState.AVAILABLE
        topic_boundaries = topic_obs.data.get("boundaries", []) if has_topic_analysis else []

        for sent in sentences:
            text_lower = sent.text.lower().strip()
            clean_text = re.sub(r'[^\w\s]', '', text_lower)
            words = text_lower.split()
            if not words:
                continue

            matched_cue = None
            conf = 0.0
            from_topic = "previous_section"
            to_topic = "next_section"

            # Check specific discourse transition phrases
            for cue in transition_cues:
                if text_lower.startswith(cue.lower()) or (f" {cue.lower()} " in text_lower and len(words) > 3):
                    # Word "now" alone is ambiguous and casual.
                    # Only qualify "now" when structured as a discourse transition marker!
                    if cue.strip() == "now":
                        # Must be at sentence start and followed by an action/proposal: "now let's", "now we", "now moving on"
                        if not (text_lower.startswith("now let") or text_lower.startswith("now we") or text_lower.startswith("now moving") or text_lower.startswith("now,")):
                            continue
                    matched_cue = cue
                    conf = 0.82
                    break

            # If verified with explicit topic boundaries
            if has_topic_analysis:
                for b in topic_boundaries:
                    b_time = int(b.get("time_us", b.get("start_us", 0)))
                    if abs(b_time - sent.start_us) < 1_500_000: # Within 1.5s of topic shift
                        conf = max(conf, 0.90)
                        from_topic = b.get("from_topic", from_topic)
                        to_topic = b.get("to_topic", to_topic)
                        if not matched_cue:
                            matched_cue = f"topic_shift:{from_topic}->{to_topic}"
                        break

            if matched_cue and conf >= meta.confidence_requirements.get("min_confidence", 0.70):
                # Transition occurs at sentence start
                signals.append(EditorialSignal(
                    signal_type=SignalType.SECTION_BOUNDARY,
                    start_us=sent.start_us,
                    end_us=min(sent.start_us + 1_000_000, sent.end_us),
                    confidence=conf,
                    importance=0.80,
                    source_rule=meta.rule_id,
                    evidence=[{
                        "matched_cue": matched_cue,
                        "sentence_text": sent.text,
                        "start_sec": sent.start_us / 1_000_000.0,
                    }],
                    metadata={
                        "from_topic": from_topic,
                        "to_topic": to_topic,
                        "transition_cue": matched_cue
                    },
                    provenance={"rule_id": meta.rule_id, "priority": meta.priority}
                ))

        return signals, {"rule_id": meta.rule_id, "signals_count": len(signals)}

    # ------------------------------------------------------------------------
    # RULE 5: story.cta_ending (Priority 820)
    # ------------------------------------------------------------------------
    def _eval_cta_ending(
        self,
        meta: StoryRuleMetadata,
        context: StoryContext,
        sentences: List[StorySentence]
    ) -> Tuple[List[EditorialSignal], Dict[str, Any]]:
        """Identifies Call-To-Action directives and closing summary segments.
        
        CRITICAL: Does NOT classify every occurrence of words like 'comment' as CTA.
        Uses sentence context (imperative commands) and timeline position.
        """
        signals: List[EditorialSignal] = []
        cta_verbs = self.registry.parameters.get("cta_verbs", [])
        ending_phrases = self.registry.parameters.get("ending_phrases", [])
        cta_min_ratio = self.registry.parameters.get("cta_min_position_ratio", 0.40)
        ending_min_ratio = self.registry.parameters.get("ending_min_position_ratio", 0.70)

        cta_cutoff_us = int(context.duration_us * cta_min_ratio)
        ending_cutoff_us = int(context.duration_us * ending_min_ratio)

        for sent in sentences:
            text_lower = sent.text.lower()
            clean_text = re.sub(r'[^\w\s]', '', text_lower)

            # 1. CTA Evaluation
            is_cta = False
            cta_cue = None
            # Must be in the latter portion of the video or directive
            if sent.start_us >= cta_cutoff_us or context.duration_us <= 0:
                for verb in cta_verbs:
                    # Look for imperative directive patterns rather than casual mention:
                    # E.g. "comment below", "leave a comment", "tell me in the comments", "make sure to subscribe", "follow for more"
                    is_directive = False
                    if verb == "comment":
                        is_directive = any(p in text_lower for p in ("comment below", "leave a comment", "comments section", "in the comment", "in comment section", "tell me in"))
                    elif verb == "share":
                        is_directive = any(p in text_lower for p in ("share this", "share with", "share to"))
                    elif verb == "follow":
                        is_directive = any(p in text_lower for p in ("follow for", "follow me", "follow us", "make sure to follow"))
                    elif verb == "subscribe":
                        is_directive = any(p in text_lower for p in ("subscribe", "hit subscribe", "subscribe to"))
                    elif verb == "save":
                        is_directive = any(p in text_lower for p in ("save this", "save for later", "save and"))
                    elif verb in ("click", "link in bio", "dm me"):
                        is_directive = verb in text_lower

                    if is_directive:
                        is_cta = True
                        cta_cue = verb
                        break

            if is_cta:
                signals.append(EditorialSignal(
                    signal_type=SignalType.CTA,
                    start_us=sent.start_us,
                    end_us=sent.end_us,
                    confidence=0.92,
                    importance=0.86,
                    source_rule=meta.rule_id,
                    evidence=[{
                        "cta_cue": cta_cue,
                        "sentence_text": sent.text,
                        "start_sec": sent.start_us / 1_000_000.0,
                    }],
                    metadata={"cta_cue": cta_cue, "text": sent.text},
                    provenance={"rule_id": meta.rule_id, "priority": meta.priority}
                ))

            # 2. Ending Evaluation
            is_ending = False
            ending_cue = None
            if sent.start_us >= ending_cutoff_us or context.duration_us <= 0:
                for phrase in ending_phrases:
                    if phrase in text_lower:
                        is_ending = True
                        ending_cue = phrase
                        break

            if is_ending:
                signals.append(EditorialSignal(
                    signal_type=SignalType.ENDING,
                    start_us=sent.start_us,
                    end_us=sent.end_us,
                    confidence=0.90,
                    importance=0.85,
                    source_rule=meta.rule_id,
                    evidence=[{
                        "ending_cue": ending_cue,
                        "sentence_text": sent.text,
                        "start_sec": sent.start_us / 1_000_000.0,
                    }],
                    metadata={"ending_cue": ending_cue, "text": sent.text},
                    provenance={"rule_id": meta.rule_id, "priority": meta.priority}
                ))

        return signals, {"rule_id": meta.rule_id, "signals_count": len(signals)}
