"""Audio extraction wrapper (delegates to ffmpeg_utils)."""
from __future__ import annotations

import logging

from . import ffmpeg_utils

log = logging.getLogger("substile.audio")


def extract_audio_for_whisper(input_video: str, output_wav: str) -> str:
    """Extract a 16 kHz mono WAV suitable for faster-whisper.

    Returns the path to the produced WAV.
    """
    log.info("Extracting audio -> %s", output_wav)
    ffmpeg_utils.extract_audio(input_video, output_wav)
    return output_wav
