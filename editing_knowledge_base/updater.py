"""Knowledge Base Updater.
Allows versioned injection of new short-form editing trends, rules, and styles
without clobbering existing validated rules.
"""

import os
import json
import datetime

class KnowledgeBaseUpdater:
    def __init__(self, kb_dir=None):
        if kb_dir is None:
            kb_dir = os.path.dirname(os.path.abspath(__file__))
        self.kb_dir = kb_dir
        self.rules_file = os.path.join(kb_dir, "rules.json")
        self.styles_file = os.path.join(kb_dir, "styles.json")
        self.metadata_file = os.path.join(kb_dir, "metadata.json")

    def add_or_update_rule(self, new_rule, changelog_note="Added new editing rule"):
        """Adds a new rule or safely updates an existing rule by rule_id."""
        required_fields = ["rule_id", "name", "category", "provenance", "conditions", "action"]
        for f in required_fields:
            if f not in new_rule:
                raise ValueError(f"Rule missing required field: '{f}'")

        with open(self.rules_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        rules = data.get("rules", [])
        existing_idx = None
        for idx, r in enumerate(rules):
            if r["rule_id"] == new_rule["rule_id"]:
                existing_idx = idx
                break

        today_str = datetime.date.today().isoformat()
        new_rule["last_updated"] = today_str

        if existing_idx is not None:
            rules[existing_idx] = new_rule
        else:
            rules.append(new_rule)

        with open(self.rules_file, "w", encoding="utf-8") as f:
            json.dump({"rules": rules}, f, indent=2)

        # Bump minor version in metadata
        self._bump_metadata_version(changelog_note)
        return {"status": "success", "rule_id": new_rule["rule_id"], "updated": existing_idx is not None}

    def _bump_metadata_version(self, note):
        try:
            with open(self.metadata_file, "r", encoding="utf-8") as f:
                meta = json.load(f)

            cur_v = meta.get("version", "1.0.0").split(".")
            major, minor, patch = int(cur_v[0]), int(cur_v[1]), int(cur_v[2])
            new_v = f"{major}.{minor + 1}.0"
            meta["version"] = new_v
            meta["last_updated"] = datetime.date.today().isoformat()

            if "changelog" not in meta:
                meta["changelog"] = []

            meta["changelog"].append({
                "version": new_v,
                "date": datetime.date.today().isoformat(),
                "note": note
            })

            with open(self.metadata_file, "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2)
        except Exception as e:
            print(f"Warning: Could not update metadata.json: {e}")
