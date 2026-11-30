"""Resolve the export binary without a machine-specific PATH requirement."""
import shutil


def ffmpeg_executable():
    executable = shutil.which("ffmpeg")
    if executable:
        try:
            import subprocess
            subprocess.run([executable, "-version"], capture_output=True, check=True)
            return executable
        except Exception:
            pass
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError) as exc:
        raise RuntimeError("FFmpeg is required: install FFmpeg or the imageio-ffmpeg dependency") from exc
