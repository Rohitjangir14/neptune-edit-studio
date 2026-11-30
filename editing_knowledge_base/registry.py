"""Editing Knowledge Base Registry & Research Bridge.
Provides unified access to the 23 empirical style profiles and 22 candidate editing rules,
guaranteeing strict provenance tracking (VERIFIED, OBSERVED, EXPERIMENTAL) and parameter ranges.
"""

import os
import json
from typing import Dict, List, Any, Optional

KB_DIR = os.path.dirname(os.path.abspath(__file__))
STYLES_CATALOG_PATH = os.path.join(KB_DIR, "styles", "styles_catalog.json")
RULES_CATALOG_PATH = os.path.join(KB_DIR, "rules", "rules_catalog.json")

VALID_PROVENANCES = {"VERIFIED", "OBSERVED", "EXPERIMENTAL"}

class EditingKnowledgeRegistry:
    """Registry that exposes research-backed styles and rules with provenance validation."""

    def __init__(self):
        self._styles: Dict[str, Any] = {}
        self._rules: List[Dict[str, Any]] = []
        self.load()

    def load(self):
        """Loads styles and rules from catalogs."""
        if os.path.exists(STYLES_CATALOG_PATH):
            with open(STYLES_CATALOG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                self._styles = {s["style_id"]: s for s in data.get("styles", [])}

        if os.path.exists(RULES_CATALOG_PATH):
            with open(RULES_CATALOG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                self._rules = data.get("rules", [])

    def get_style(self, style_id: str) -> Optional[Dict[str, Any]]:
        """Returns the style profile for a given style ID."""
        return self._styles.get(style_id)

    def list_styles(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        """Lists styles, optionally filtered by category."""
        if category:
            return [s for s in self._styles.values() if s.get("category", "").lower() == category.lower()]
        return list(self._styles.values())

    def get_rules_for_style(self, style_id: str) -> List[Dict[str, Any]]:
        """Returns all rules compatible with a given style ID, filtering out exceptions."""
        matching = []
        for r in self._rules:
            scope = r.get("style_scope", [])
            if "all" in scope or style_id in scope:
                # Check negative exceptions
                exc = r.get("exceptions_and_conflicts", "")
                if style_id not in exc:
                    matching.append(r)
        return matching

    def get_rule_by_id(self, rule_id: str) -> Optional[Dict[str, Any]]:
        """Returns a specific rule by ID."""
        for r in self._rules:
            if r.get("rule_id") == rule_id:
                return r
        return None

    def validate_provenance_integrity(self) -> Dict[str, Any]:
        """
        Validates that 100% of rules possess valid provenance tags,
        source citations, and parameter distributions.
        """
        invalid_provenance = []
        missing_citations = []
        invalid_parameters = []

        for r in self._rules:
            rid = r.get("rule_id", "UNKNOWN")
            prov = r.get("provenance")
            if prov not in VALID_PROVENANCES:
                invalid_provenance.append((rid, prov))

            cit = r.get("source_citation", "").strip()
            if not cit:
                missing_citations.append(rid)

            params = r.get("parameters", {})
            for p_name, p_val in params.items():
                if isinstance(p_val, dict) and "min" in p_val and "max" in p_val:
                    p_min = p_val["min"]
                    p_max = p_val["max"]
                    p_med = p_val.get("median", p_min)
                    if not (p_min <= p_med <= p_max):
                        invalid_parameters.append((rid, p_name, p_val))

        is_valid = (len(invalid_provenance) == 0 and
                    len(missing_citations) == 0 and
                    len(invalid_parameters) == 0)

        return {
            "is_valid": is_valid,
            "total_rules": len(self._rules),
            "total_styles": len(self._styles),
            "invalid_provenance": invalid_provenance,
            "missing_citations": missing_citations,
            "invalid_parameters": invalid_parameters
        }

# Global singleton
editing_registry = EditingKnowledgeRegistry()
