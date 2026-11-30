"""Perceptual duplicate and near-duplicate detector for Neptune Multi-Source Selects Engine V1.

Identifies redundant takes and similar shots across media assets using compact perceptual
fingerprints and normalized color histograms.
"""
from __future__ import annotations

import uuid
from typing import Dict, List, Optional, Tuple

from .models import DuplicateGroup, SelectStatus, SourceMoment


def hamming_similarity(hash1: str, hash2: str) -> float:
    """Computes normalized similarity [0.0..1.0] from 64-bit binary perceptual hashes."""
    if not hash1 or not hash2 or len(hash1) != len(hash2):
        return 0.0
    distance = sum(c1 != c2 for c1, c2 in zip(hash1, hash2))
    return 1.0 - (distance / float(len(hash1)))


class DuplicateDetector:
    """Detects and clusters duplicate or near-duplicate moments."""

    def __init__(self, *, similarity_threshold: float = 0.88):
        self.similarity_threshold = similarity_threshold

    def detect_duplicates(
        self,
        moments: List[SourceMoment],
    ) -> Tuple[List[SourceMoment], List[DuplicateGroup]]:
        """Groups duplicate moments and marks preferred vs subordinate candidates."""
        # Only compare moments that have perceptual hashes
        hashable = [m for m in moments if m.metadata.get("perceptual_hash")]
        if len(hashable) < 2:
            return moments, []

        groups: List[DuplicateGroup] = []
        assigned: Dict[str, str] = {} # moment_id -> group_id

        for i in range(len(hashable)):
            m1 = hashable[i]
            h1 = m1.metadata["perceptual_hash"]
            cluster = [m1]

            for j in range(i + 1, len(hashable)):
                m2 = hashable[j]
                if m2.moment_id in assigned:
                    continue
                h2 = m2.metadata["perceptual_hash"]
                sim = hamming_similarity(h1, h2)
                if sim >= self.similarity_threshold:
                    cluster.append(m2)

            if len(cluster) > 1:
                group_id = f"dup_grp_{uuid.uuid4().hex[:8]}"
                # Choose preferred candidate by highest technical quality (sharpness * exposure_score)
                cluster.sort(
                    key=lambda m: (
                        m.quality_signals.sharpness * m.quality_signals.exposure_score,
                        m.quality_signals.motion_score,
                    ),
                    reverse=True,
                )
                preferred = cluster[0]
                member_ids = [m.moment_id for m in cluster]

                # Annotate moments
                for m in cluster:
                    m.duplicate_group_id = group_id
                    is_pref = (m.moment_id == preferred.moment_id)
                    m.is_duplicate_preferred = is_pref
                    if not is_pref and m.status == SelectStatus.CANDIDATE:
                        m.status = SelectStatus.DUPLICATE_SUBORDINATE
                    assigned[m.moment_id] = group_id

                avg_sim = float(hamming_similarity(cluster[0].metadata["perceptual_hash"], cluster[1].metadata["perceptual_hash"]))
                groups.append(
                    DuplicateGroup(
                        group_id=group_id,
                        similarity=round(avg_sim, 4),
                        preferred_moment_id=preferred.moment_id,
                        member_moment_ids=member_ids,
                    )
                )

        return moments, groups
