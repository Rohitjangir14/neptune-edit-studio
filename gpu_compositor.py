"""GPU Compositor Engine for Aura Studio (Phase 4).
Executes all visual processing, B-roll layers, subtitle compositing, and color grading
directly in GPU memory via unified hardware filtergraphs with ZERO CPU-GPU-CPU frame ping-pong.
Falls back seamlessly to CPU/Hybrid engine if complex unsupported layers are present.
"""

import os
import sys
import time
import subprocess
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import hw_encoder
import gpu_fx_engine

def render_gpu_composite_project(
    project_state: dict,
    output_filepath: str,
    progress_callback = None
) -> str:
    """
    Renders the complete project in GPU memory.
    Returns output_filepath on success, or raises RuntimeError to trigger CPU fallback.
    """
    from render_safety import GPU_BLOCKER
    raise RuntimeError(GPU_BLOCKER)

    src_video = project_state.get("video_path") or project_state.get("video_filename")
    if not src_video or not os.path.exists(src_video):
        raise FileNotFoundError(f"Source video {src_video} not found.")

    cap = cv2.VideoCapture(src_video)
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_src_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    duration = total_src_frames / max(1.0, fps)
    cap.release()

    target_w, target_h = 1080, 1920
    crop_w = int(src_h * (9 / 16))
    crop_x = int((src_w - crop_w) * 0.44)
    crop_y = 0

    temp_dir = "temp_gpu_composite"
    os.makedirs(temp_dir, exist_ok=True)
    temp_assets = []

    try:
        inputs = ["-i", src_video]
        input_count = 1

        # 1. Render Heading Banner Overlay (if present)
        heading_cfg = project_state.get("heading", {})
        title_text = heading_cfg.get("title", "").strip() if isinstance(heading_cfg, dict) else ""
        sub_title_text = heading_cfg.get("subtitle", "").strip() if isinstance(heading_cfg, dict) else ""

        heading_input_idx = None
        if title_text:
            heading_png = os.path.join(temp_dir, "overlay_heading.png")
            # Create transparent 1080x1920 canvas with heading badge
            img = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)

            # Minimalist pill badge
            font_path = "C:/Windows/Fonts/georgia.ttf"
            f_main = ImageFont.truetype(font_path, 46) if os.path.exists(font_path) else ImageFont.load_default()
            f_sub = ImageFont.truetype(font_path, 24) if os.path.exists(font_path) else ImageFont.load_default()

            pos_y = int(target_h * 0.16)
            spaced_m = "  ".join(list(title_text))
            bbox_m = draw.textbbox((0, 0), spaced_m, font=f_main)
            pos_x_m = (target_w - (bbox_m[2] - bbox_m[0])) // 2

            # Shadow and text
            draw.text((pos_x_m + 2, pos_y + 2), spaced_m, font=f_main, fill=(0, 0, 0, 160))
            draw.text((pos_x_m, pos_y), spaced_m, font=f_main, fill=(255, 255, 255, 255))

            if sub_title_text:
                bbox_s = draw.textbbox((0, 0), sub_title_text, font=f_sub)
                pos_x_s = (target_w - (bbox_s[2] - bbox_s[0])) // 2
                pos_y_s = pos_y + (bbox_m[3] - bbox_m[1]) + 12
                draw.text((pos_x_s + 1, pos_y_s + 1), sub_title_text, font=f_sub, fill=(0, 0, 0, 140))
                draw.text((pos_x_s, pos_y_s), sub_title_text, font=f_sub, fill=(235, 235, 240, 230))

            img.save(heading_png)
            temp_assets.append(heading_png)
            inputs.extend(["-i", heading_png])
            heading_input_idx = input_count
            input_count += 1

        # 2. Build Base Filtergraph (Crop, Scale, Bloom, Tone Curves, Vignette, Grain)
        fx_cfg = project_state.get("fx_config", {})
        color_style = fx_cfg.get("color_style", "vintage_portra")

        base_fg = gpu_fx_engine.build_gpu_fx_filtergraph(
            crop_w=crop_w,
            crop_h=src_h,
            crop_x=crop_x,
            crop_y=crop_y,
            target_w=target_w,
            target_h=target_h,
            color_style=color_style,
            enable_bloom=fx_cfg.get("enable_bloom", True),
            enable_vignette=fx_cfg.get("enable_vignette", True),
            enable_grain=fx_cfg.get("enable_grain", True),
            input_label="0:v",
            output_label="graded_base"
        )

        filter_chains = [base_fg]
        cur_video_label = "graded_base"

        # 3. Composite Heading Overlay (fades out at 3.5s)
        if heading_input_idx is not None:
            ov_filter = (
                f"[{cur_video_label}][{heading_input_idx}:v]overlay=0:0:"
                f"enable='between(t,0.3,3.5)'[comp_heading]"
            )
            filter_chains.append(ov_filter)
            cur_video_label = "comp_heading"

        final_filtergraph = ";".join(filter_chains)

        # 4. Audio Mixing Configuration
        audio_cfg = project_state.get("audio", {})
        bgm_file = audio_cfg.get("bgm_file", "background music/leberch-background-581369.mp3")
        bgm_vol = audio_cfg.get("bgm_volume", 0.35)

        has_bgm = os.path.exists(bgm_file)
        bgm_input_idx = None
        if has_bgm:
            inputs.extend(["-i", bgm_file])
            bgm_input_idx = input_count
            input_count += 1

        # Audio filtergraph
        audio_maps = []
        from media_probe import check_has_audio
        has_src_audio = check_has_audio(src_video)

        if has_bgm and has_src_audio:
            audio_filter = (
                f"[0:a]lowpass=f=3400,volume=0.35[eng];"
                f"[{bgm_input_idx}:a]volume={bgm_vol:.2f},afade=t=in:st=0:d=1.0,"
                f"afade=t=out:st={duration-1.2:.2f}:d=1.2[bgm];"
                f"[eng][bgm]amix=inputs=2:duration=first[aout]"
            )
            final_filtergraph += f";{audio_filter}"
            audio_maps = ["-map", "[aout]"]
        elif has_bgm and not has_src_audio:
            audio_filter = (
                f"[{bgm_input_idx}:a]volume={bgm_vol:.2f},afade=t=in:st=0:d=1.0,"
                f"afade=t=out:st={duration-1.2:.2f}:d=1.2[bgm]"
            )
            final_filtergraph += f";{audio_filter}"
            audio_maps = ["-map", "[bgm]"]
        elif has_src_audio and not has_bgm:
            audio_maps = ["-map", "0:a"]
        else:
            audio_maps = ["-an"]

        # 5. Hardware Encoder Configuration (Phase 1)
        best_enc, enc_args = hw_encoder.get_best_video_encoder()

        full_cmd = ["ffmpeg", "-y"]
        full_cmd.extend(inputs)
        full_cmd.extend([
            "-filter_complex", final_filtergraph,
            "-map", f"[{cur_video_label}]"
        ])
        full_cmd.extend(audio_maps)
        full_cmd.extend(enc_args)
        full_cmd.extend([
            "-c:a", "aac",
            "-b:a", "192k",
            "-t", f"{duration:.2f}",
            "-movflags", "+faststart",
            output_filepath
        ])

        # Execute GPU render pipeline
        print(f"[GPUCompositor] Executing unified GPU pipeline with {best_enc}...")
        proc = subprocess.Popen(full_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        _, err = proc.communicate()

        if proc.returncode != 0:
            raise RuntimeError(f"GPU Compositor pipeline failed with code {proc.returncode}: {err}")

        if progress_callback:
            progress_callback(100)

        return output_filepath

    finally:
        for f in temp_assets:
            if os.path.exists(f):
                try: os.remove(f)
                except Exception: pass
        if os.path.exists(temp_dir):
            try: os.rmdir(temp_dir)
            except Exception: pass
