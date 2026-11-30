"""Production eligibility of the two legacy FFmpeg graph implementations.

Hardware encoding is independent of compositing eligibility. Keep these graphs
out of export dispatch until cut-clock, crop, audio and effect parity are proved.
"""

ACCELERATED_BLOCKER = (
    "Direct filtergraph is quarantined: canonical crop/audio and global frame-clock "
    "parity are not implemented. Use the shared CPU compositor with optional hardware encoding."
)
GPU_BLOCKER = (
    "Legacy GPU compositor is quarantined: fixed canvas/crop and implicit creative "
    "effects do not represent saved project edits. Use the shared compositor."
)
