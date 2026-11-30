"""faster-whisper wrapper with model caching and hardware detection."""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

from . import config
from .transcription import WordTimestamp

log = logging.getLogger("substile.whisper")


def _add_cuda_dll_paths() -> None:
    """Add NVIDIA pip-package DLL directories to the OS DLL search path.

    The `nvidia-cublas-cu12` and `nvidia-cudnn-cu12` pip packages install
    CUDA runtime DLLs (cublas64_12.dll, cudnn64_9.dll, etc.) into
    site-packages/nvidia/*/bin/. CTranslate2 needs these at import/inference
    time but doesn't search there by default. We add them via
    os.add_dll_directory (Windows 8+) so the DLLs become loadable.
    """
    if os.name != "nt":
        return
    for sp in sys.path:
        if "site-packages" not in sp:
            continue
        nvidia_root = Path(sp) / "nvidia"
        if not nvidia_root.exists():
            continue
        for sub in nvidia_root.iterdir():
            bindir = sub / "bin"
            if bindir.exists():
                try:
                    os.add_dll_directory(str(bindir))
                except (OSError, AttributeError):
                    pass


_add_cuda_dll_paths()


def detect_device() -> tuple[str, str, str]:
    """Return (device, compute_type, label) for faster-whisper.

    Forces CUDA. Does NOT fall back to CPU.
    Tries float16 first; if that fails at load time, tries int8_float16.
    If CUDA is unavailable, raises RuntimeError.
    """
    try:
        import ctranslate2  # type: ignore

        count_fn = getattr(ctranslate2, "get_cuda_device_count", None)
        if count_fn is not None:
            try:
                gpu_count = count_fn()
                if gpu_count > 0 and _cuda_libs_available():
                    return "cuda", "float16", "NVIDIA GPU / CUDA"
            except Exception:
                pass
    except Exception:
        pass
    raise RuntimeError(
        "Large-v3 GPU mode was requested but CUDA is unavailable.\n"
        "Check NVIDIA drivers / CUDA / CTranslate2 configuration."
    )


def _cuda_libs_available() -> bool:
    """Check that the CUDA runtime DLLs CTranslate2 needs are loadable.

    CTranslate2 4.x requires cublas64_12.dll and cudnn libs from CUDA 12.x.
    A machine with only the NVIDIA display driver (no CUDA Toolkit) will pass
    `get_cuda_device_count()` but fail at inference with a missing-DLL error.
    """
    import ctypes

    candidates = [
        "cublas64_12.dll",
        "cublas64_11.dll",
        "cudart64_12.dll",
        "cudart64_110.dll",
    ]
    for lib in candidates:
        try:
            ctypes.CDLL(lib)
            return True
        except OSError:
            continue
    return False


def _cuda_available() -> bool:
    """Best-effort CUDA availability check (kept for compatibility)."""
    try:
        import ctranslate2  # type: ignore

        count_fn = getattr(ctranslate2, "get_cuda_device_count", None)
        if count_fn is None:
            return False
        try:
            return count_fn() > 0 and _cuda_libs_available()
        except Exception:
            return False
    except Exception:
        return False


class WhisperEngine:
    """Caching wrapper around faster-whisper's WhispertModel."""

    def __init__(self) -> None:
        self.current_model_name: str | None = None
        self.model: Any = None
        self.device: str = "cpu"
        self.compute_type: str = "int8"
        self.label: str = "CPU"
        self._refresh_hardware()

    def _refresh_hardware(self) -> None:
        self.device, self.compute_type, self.label = detect_device()
        log.info("Hardware: %s (device=%s, compute_type=%s)",
                 self.label, self.device, self.compute_type)

    def load_model(self, model_name: str) -> None:
        """Load (or reuse) a Whisper model. Reloads only when the name changes.

        Forces CUDA. Tries float16 first; if OOM, tries int8_float16.
        Does NOT fall back to CPU.
        """
        if model_name == self.current_model_name and self.model is not None:
            log.info("Reusing cached Whisper model: %s", model_name)
            return
        # Free previous model first.
        self.unload()
        log.info("Loading Whisper model: %s on %s/%s", model_name, self.device, self.compute_type)

        # Print GPU info before loading
        self._log_gpu_info()

        from faster_whisper import WhisperModel  # type: ignore

        dl_root = str(config.MODELS_DIR) if config.MODELS_DIR.exists() else None

        # Try float16 first
        try:
            self.model = WhisperModel(
                model_name, device="cuda", compute_type="float16",
                download_root=dl_root,
            )
            self.device = "cuda"
            self.compute_type = "float16"
            self.current_model_name = model_name
            log.info("Large-v3 successfully loaded on NVIDIA GPU (float16).")
            return
        except Exception as e:
            msg = str(e).lower()
            if "memory" not in msg and "out of memory" not in msg:
                # Not an OOM error — raise immediately
                raise RuntimeError(
                    f"Failed to load {model_name} on CUDA (float16): {e}\n"
                    "Large-v3 GPU mode was requested but CUDA is unavailable."
                ) from e
            log.warning("CUDA float16 OOM (%s). Trying int8_float16.", e)

        # Try int8_float16 (uses less VRAM, still on GPU)
        try:
            self.model = WhisperModel(
                model_name, device="cuda", compute_type="int8_float16",
                download_root=dl_root,
            )
            self.device = "cuda"
            self.compute_type = "int8_float16"
            self.label = "NVIDIA GPU / CUDA (int8_float16)"
            self.current_model_name = model_name
            log.info("Large-v3 successfully loaded on NVIDIA GPU (int8_float16).")
            return
        except Exception as e:
            raise RuntimeError(
                f"Failed to load {model_name} on CUDA (int8_float16): {e}\n"
                "Large-v3 GPU mode was requested but CUDA is unavailable.\n"
                "Check NVIDIA drivers / CUDA / CTranslate2 configuration."
            ) from e

    def _log_gpu_info(self) -> None:
        """Log GPU name, VRAM, and model info before loading."""
        log.info("GPU detected: %s", self.label)
        try:
            import subprocess
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0 and result.stdout.strip():
                info = result.stdout.strip().split(", ")
                if len(info) >= 2:
                    log.info("GPU name: %s", info[0])
                    log.info("GPU VRAM: %s", info[1])
        except Exception:
            pass
        log.info("Whisper model: large-v3")
        log.info("Device: cuda")
        log.info("Compute type: %s", self.compute_type)

    def unload(self) -> None:
        if self.model is not None:
            try:
                del self.model
            except Exception:
                pass
        self.model = None
        self.current_model_name = None

    def transcribe(
        self,
        audio_path: str,
        *,
        language: str | None = None,
        initial_prompt: str | None = None,
        vad_filter: bool = True,
    ) -> list[WordTimestamp]:
        """Transcribe audio and return a flat list of WordTimestamp objects.

        Runs on CUDA only. No CPU fallback.
        """
        if self.model is None:
            raise RuntimeError("Whisper model is not loaded.")

        kwargs: dict[str, Any] = {
            "word_timestamps": True,
            "vad_filter": vad_filter,
            "beam_size": 5,
            "task": "transcribe",
        }
        if language:
            kwargs["language"] = language
        if initial_prompt:
            kwargs["initial_prompt"] = initial_prompt

        try:
            segments, _info = self.model.transcribe(audio_path, **kwargs)
            words = self._collect_words(segments)
        except Exception as e:
            raise RuntimeError(
                f"CUDA transcription failed: {e}\n"
                "Large-v3 GPU mode was requested but CUDA failed during inference."
            ) from e

        log.info("Transcription complete: %d words (device=%s, compute=%s)",
                 len(words), self.device, self.compute_type)
        return words

    @staticmethod
    def _collect_words(segments) -> list[WordTimestamp]:
        """Flatten faster-whisper segments into WordTimestamp objects."""
        words: list[WordTimestamp] = []
        for seg in segments:
            for w in (getattr(seg, "words", None) or []):
                text = (w.word or "").strip()
                if not text:
                    continue
                words.append(WordTimestamp(text=text, start=float(w.start), end=float(w.end)))
        return words

    # -- chunked transcription ---------------------------------------------

    def transcribe_chunks(
        self,
        chunk_wav_paths: list[str],
        chunks: list,  # list[AudioChunk]
        *,
        language: str | None = None,
        initial_prompt: str | None = None,
        vad_filter: bool = True,
        progress_fn=None,
    ) -> list[WordTimestamp]:
        """Transcribe multiple audio chunks and return merged global WordTimestamps.

        The model must already be loaded (load_model called once).
        Each chunk's local timestamps are converted to global timestamps
        using chunk.transcription_start as the offset.
        Overlapping words from forced-cut overlaps are de-duplicated.
        """
        if self.model is None:
            raise RuntimeError("Whisper model is not loaded.")
        if len(chunk_wav_paths) != len(chunks):
            raise ValueError("chunk_wav_paths and chunks must have the same length.")

        all_words: list[WordTimestamp] = []
        prev_context = ""

        for i, (wav_path, chunk) in enumerate(zip(chunk_wav_paths, chunks)):
            if progress_fn:
                progress_fn(f"Transcribing part {i+1}/{len(chunks)}", (i + 0.5) / len(chunks))

            log.info("Transcribing chunk %d/%d: %.2f -> %.2f [trans_start=%.2f] [%s]",
                     i + 1, len(chunks), chunk.start, chunk.end,
                     chunk.transcription_start, chunk.split_reason)

            # Build initial_prompt: domain context + previous chunk context
            prompt_parts = []
            if initial_prompt:
                prompt_parts.append(initial_prompt)
            if prev_context:
                prompt_parts.append(prev_context[-300:])
            chunk_prompt = " ".join(prompt_parts) if prompt_parts else None

            kwargs: dict[str, Any] = {
                "word_timestamps": True,
                "vad_filter": vad_filter,
                "beam_size": 5,
                "task": "transcribe",
            }
            if language:
                kwargs["language"] = language
            if chunk_prompt:
                kwargs["initial_prompt"] = chunk_prompt

            try:
                segments, _info = self.model.transcribe(wav_path, **kwargs)
                local_words = self._collect_words(segments)
            except Exception as e:
                raise RuntimeError(
                    f"CUDA transcription failed on chunk {i+1}: {e}"
                ) from e

            # Convert local timestamps to global
            offset = chunk.transcription_start
            global_words = [
                WordTimestamp(
                    text=w.text,
                    start=w.start + offset,
                    end=w.end + offset,
                )
                for w in local_words
            ]

            log.info("  Chunk %d: %d local words -> %d global words (offset=%.2f)",
                     i + 1, len(local_words), len(global_words), offset)

            # Update previous context for next chunk
            if global_words:
                prev_context = " ".join(w.text for w in global_words[-10:])

            all_words.extend(global_words)

        # Sort by global timestamp
        all_words.sort(key=lambda w: (w.start, w.end))

        # De-duplicate overlapping words from forced cuts
        all_words = _deduplicate_overlap_words(all_words)

        log.info("Merged %d chunks -> %d global words (after dedup)",
                 len(chunks), len(all_words))
        if all_words:
            log.info("Final word: %r at %.2f-%.2f",
                     all_words[-1].text, all_words[-1].start, all_words[-1].end)

        return all_words


def _deduplicate_overlap_words(
    words: list[WordTimestamp],
    *,
    time_tolerance: float = 0.15,
    text_match_threshold: float = 0.8,
) -> list[WordTimestamp]:
    """Remove duplicate words caused by transcription overlap on forced cuts.

    Two words are considered duplicates if:
    - Their time ranges overlap significantly (>50% of the shorter word)
    - Their text is identical (case-insensitive) or very similar

    When duplicates are found, keep the one with the longer duration
    (more complete timing).
    """
    if len(words) < 2:
        return words

    result: list[WordTimestamp] = []
    used = [False] * len(words)

    for i, w in enumerate(words):
        if used[i]:
            continue
        # Check if this word duplicates any subsequent word
        best = w
        best_idx = i
        for j in range(i + 1, len(words)):
            if used[j]:
                continue
            wj = words[j]
            # Check time overlap
            overlap_start = max(w.start, wj.start)
            overlap_end = min(w.end, wj.end)
            overlap = max(0.0, overlap_end - overlap_start)
            shorter_dur = min(w.end - w.start, wj.end - wj.start)
            if shorter_dur <= 0:
                continue
            overlap_ratio = overlap / shorter_dur
            # Check text similarity
            text_sim = _text_similarity(w.text.lower(), wj.text.lower())
            if overlap_ratio > 0.5 and text_sim >= text_match_threshold:
                # Duplicate — keep the one with longer duration
                if (wj.end - wj.start) > (best.end - best.start):
                    best = wj
                    best_idx = j
                used[j] = True
        used[best_idx] = True
        result.append(best)

    return result


def _text_similarity(a: str, b: str) -> float:
    """Simple text similarity based on character-level overlap."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    # Strip punctuation for comparison
    import re
    a_clean = re.sub(r'[^\w\s]', '', a).strip()
    b_clean = re.sub(r'[^\w\s]', '', b).strip()
    if a_clean == b_clean:
        return 1.0
    # Simple ratio based on common characters
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a_clean, b_clean).ratio()
