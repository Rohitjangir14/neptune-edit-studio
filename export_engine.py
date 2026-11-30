"""High-Performance Optimized Video Export Engine for AI Video Editor Studio.
Optimizations:
- Pre-rendered RGBA Overlay Caching (Subtitles & Heading cached once before loop)
- Zero-copy NumPy Vectorized Alpha Blending (<0.3ms per frame)
- Multi-threaded FFmpeg rawvideo pipe with fast encoding presets
- Full 1080x1920 broadcast cover for all Pixabay visual assets
- Karaoke dynamic badges and custom typography styles
"""
import os
import sys
import json
import copy
import time
import subprocess
from owned_process import popen as owned_popen, run as owned_run, process_scope, terminate_tree
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import hw_encoder
import render_backend
import gpu_compositor
from editing_core.models import CanonicalTimeline
from editing_core.rendering import TimelineFrameReader, render_voice_timeline, output_dimensions
from ffmpeg_runtime import ffmpeg_executable
from editing_core.timebase import output_frame_count, output_frame_time_us
from editing_core.migrations import migrate_timeline_dict
from editing_core.media import resolve_canonical_media

sys.stdout.reconfigure(encoding='utf-8')

FONT_MAP = {
    "Georgia": {
        "normal": "C:/Windows/Fonts/georgia.ttf",
        "bold": "C:/Windows/Fonts/georgiab.ttf",
        "italic": "C:/Windows/Fonts/georgiai.ttf",
        "bold_italic": "C:/Windows/Fonts/georgiaz.ttf"
    },
    "Arial": {
        "normal": "C:/Windows/Fonts/arial.ttf",
        "bold": "C:/Windows/Fonts/arialbd.ttf",
        "italic": "C:/Windows/Fonts/ariali.ttf",
        "bold_italic": "C:/Windows/Fonts/arialbi.ttf"
    },
    "Playfair": {
        "normal": "substile/fonts/PlayfairDisplay.ttf",
        "bold": "substile/fonts/PlayfairDisplay-Bold.ttf",
        "italic": "C:/Windows/Fonts/georgiai.ttf",
        "bold_italic": "C:/Windows/Fonts/georgiaz.ttf"
    },
    "Inter": {
        "normal": "substile/fonts/Inter-Medium.ttf",
        "bold": "substile/fonts/Inter-Bold.ttf",
        "italic": "C:/Windows/Fonts/ariali.ttf",
        "bold_italic": "C:/Windows/Fonts/arialbi.ttf"
    }
}

def resolve_font(family, bold=False, italic=False, size=95):
    # Normalize family name
    fam_lower = (family or "").lower().replace(" ", "").replace("_", "").replace("-", "")
    
    # 1. Check local project bundled fonts in substile/fonts/
    font_file_map = {
        "anton": "Anton-Regular.ttf",
        "bebasneue": "BebasNeue-Regular.ttf",
        "bebas": "BebasNeue-Regular.ttf",
        "bodoni": "BodoniModa.ttf",
        "bodonimoda": "BodoniModa.ttf",
        "montserrat": "Montserrat-Bold.ttf",
        "poppins": "Poppins-Bold.ttf",
        "playfair": "PlayfairDisplay.ttf",
        "playfairdisplay": "PlayfairDisplay.ttf",
        "inter": "Inter-Bold.ttf" if bold else "Inter-Medium.ttf",
        "jetbrainsmono": "Inter-Bold.ttf",
    }
    
    if fam_lower in font_file_map:
        local_candidates = [
            os.path.join("substile", "fonts", font_file_map[fam_lower]),
            os.path.join("fonts", font_file_map[fam_lower]),
        ]
        for p in local_candidates:
            if os.path.exists(p):
                try:
                    return ImageFont.truetype(p, size)
                except Exception:
                    pass

    # 2. Check FONT_MAP for system fonts
    fam_dict = FONT_MAP.get(family, None)
    if not fam_dict:
        for k in FONT_MAP:
            if k.lower() in fam_lower:
                fam_dict = FONT_MAP[k]
                break
    fam_dict = fam_dict or FONT_MAP.get("Georgia")
    
    if bold and italic:
        key = "bold_italic"
    elif bold:
        key = "bold"
    elif italic:
        key = "italic"
    else:
        key = "normal"

    fpath = fam_dict.get(key, fam_dict["normal"])
    if os.path.exists(fpath):
        try:
            return ImageFont.truetype(fpath, size)
        except Exception:
            pass

    # 3. Fallback candidates
    fallbacks = [
        os.path.join("substile", "fonts", "Montserrat-Bold.ttf"),
        os.path.join("substile", "fonts", "Inter-Bold.ttf"),
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/georgia.ttf",
        "C:/Windows/Fonts/consola.ttf",
    ]
    for fb in fallbacks:
        if os.path.exists(fb):
            try:
                return ImageFont.truetype(fb, size)
            except Exception:
                pass

    return ImageFont.load_default()

def hex_to_rgb(hex_str):
    if not hex_str or not isinstance(hex_str, str):
        return (255, 255, 255)
    hex_str = hex_str.lstrip('#')
    if len(hex_str) == 6:
        try:
            return tuple(int(hex_str[i:i+2], 16) for i in (0, 2, 4))
        except ValueError:
            return (255, 255, 255)
    elif len(hex_str) == 8:
        try:
            return tuple(int(hex_str[i:i+2], 16) for i in (0, 2, 4, 6))
        except ValueError:
            return (255, 255, 255)
    return (255, 255, 255)

def create_heading_banner(w, h, heading_cfg):
    heading_cfg = heading_cfg or {}
    has_text = bool(heading_cfg.get("title") or heading_cfg.get("subtitle"))
    if not has_text or not heading_cfg.get("enabled", has_text):
        return None

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    top_font = resolve_font("Arial", bold=True, size=72)
    sub_font = resolve_font("Arial", bold=True, size=48)

    top_text = heading_cfg.get("title") or ""
    sub_text = heading_cfg.get("subtitle") or ""
    pill_y = heading_cfg.get("top_offset", 120)
    title_rgb = hex_to_rgb(heading_cfg.get("title_color", "#B40028"))

    # Pill background color with alpha
    pill_bg_raw = heading_cfg.get("pill_bg", "#FFDCE6EB")
    pill_bg_rgb = hex_to_rgb(pill_bg_raw)
    pill_fill = (pill_bg_rgb[0], pill_bg_rgb[1], pill_bg_rgb[2], 235)

    pill_h = 100
    pill_pad = 50
    top_w = int(draw.textlength(top_text, font=top_font)) + pill_pad * 2
    pill_x = (w - top_w) // 2
    draw.rounded_rectangle([pill_x, pill_y, pill_x + top_w, pill_y + pill_h], radius=50, fill=pill_fill)

    top_bbox = draw.textbbox((0, 0), top_text, font=top_font)
    top_text_h = top_bbox[3] - top_bbox[1]
    top_x = (w - int(draw.textlength(top_text, font=top_font))) // 2
    top_y = pill_y + (pill_h - top_text_h) // 2
    draw.text((top_x, top_y), top_text, font=top_font, fill=(title_rgb[0], title_rgb[1], title_rgb[2], 255))

    sub_w = int(draw.textlength(sub_text, font=sub_font))
    sub_x = (w - sub_w) // 2
    sub_y = pill_y + pill_h + 15
    draw.text((sub_x + 2, sub_y + 2), sub_text, font=sub_font, fill=(0, 0, 0, 180))
    draw.text((sub_x, sub_y), sub_text, font=sub_font, fill=(255, 255, 255, 255))

    return img

def wrap_subtitle_text(draw, text, font, max_width):
    if not text:
        return []
    words = text.split()
    if not words:
        return []
    lines = []
    current_line = []
    for w in words:
        test_line = " ".join(current_line + [w])
        if draw.textlength(test_line, font=font) <= max_width or not current_line:
            current_line.append(w)
        else:
            lines.append(" ".join(current_line))
            current_line = [w]
    if current_line:
        lines.append(" ".join(current_line))
    return lines

def render_karaoke_image(words, active_idx, font, pos_y, text_color, highlight_color, width, height, align, heading_img):
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    
    space_w = draw.textlength(" ", font=font)
    word_widths = [draw.textlength(w.get("word", ""), font=font) for w in words]
    total_w = sum(word_widths) + space_w * max(0, len(words) - 1)
    
    if align == "center":
        start_x = (width - total_w) // 2
    elif align == "left":
        start_x = 80
    else:
        start_x = width - total_w - 80
        
    cur_x = start_x
    pad_x = 20
    pad_y = 12
    font_size = getattr(font, "size", 95)
    
    for i, w in enumerate(words):
        w_text = w.get("word", "")
        w_w = word_widths[i]
        
        if i == active_idx:
            badge_x0 = cur_x - pad_x
            badge_y0 = pos_y - font_size * 0.15 - pad_y
            badge_x1 = cur_x + w_w + pad_x
            badge_y1 = pos_y + font_size * 0.85 + pad_y
            draw.rounded_rectangle([badge_x0, badge_y0, badge_x1, badge_y1], radius=20, fill=highlight_color + (255,))
            draw.text((cur_x, pos_y), w_text, font=font, fill=(255, 255, 255, 255))
        else:
            draw.text((cur_x, pos_y), w_text, font=font, fill=(255, 255, 255, 217))
            
        cur_x += w_w + space_w
        
    if heading_img is not None:
        img.paste(heading_img, (0, 0), heading_img)
        
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGBA2BGRA)

def render_standard_subtitle_image(text, font, pos_y, text_color, underline, width, height, align, heading_img):
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    
    max_w = width - 160
    lines = wrap_subtitle_text(draw, text, font, max_w)
    
    font_size = getattr(font, "size", 95)
    line_height = int(font_size * 1.25)
    
    for idx, line in enumerate(lines):
        line_w = int(draw.textlength(line, font=font))
        if align == "center":
            tx = (width - line_w) // 2
        elif align == "left":
            tx = 80
        else:
            tx = width - line_w - 80
            
        line_y = pos_y + idx * line_height
        draw.text((tx, line_y), line, font=font, fill=text_color + (255,))
        
        if underline:
            underline_y = line_y + int(font_size * 0.95)
            draw.line([(tx, underline_y), (tx + line_w, underline_y)], fill=text_color + (255,), width=4)
            
    if heading_img is not None:
        img.paste(heading_img, (0, 0), heading_img)
        
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGBA2BGRA)

def fast_alpha_blend(base_bgr, overlay_bgra):
    """Alpha blends RGBA/BGRA overlay onto BGR base preserving antialiased edges and drop shadows."""
    alpha = overlay_bgra[:, :, 3]
    mask = alpha > 0
    if not np.any(mask):
        return base_bgr
    
    a = (alpha[mask].astype(np.float32) / 255.0)[:, np.newaxis]
    ov = overlay_bgra[mask, :3].astype(np.float32)
    base = base_bgr[mask].astype(np.float32)
    blended = np.clip(a * ov + (1.0 - a) * base, 0, 255).astype(np.uint8)
    base_bgr[mask] = blended
    return base_bgr

def check_has_audio(filepath):
    """Check if media file has an audio stream."""
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "a:0",
            "-show_entries", "stream=codec_type",
            "-of", "default=noprint_wrappers=1:nokey=1",
            filepath
        ]
        res = owned_run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        return "audio" in res.stdout.lower()
    except Exception:
        # Some bundled FFmpeg distributions omit the separate ffprobe binary.
        try:
            probe = owned_run([ffmpeg_executable(), "-i", filepath], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE, text=True)
            return "Audio:" in (probe.stderr or "")
        except Exception:
            return False

def resolve_source_video(src_video: str) -> str:
    """Resolve a source video path against standard storage directories."""
    if not src_video:
        return ""
    if os.path.exists(src_video):
        return src_video
    candidates = [
        os.path.join("input_videos", os.path.basename(src_video)),
        os.path.join("uploads", os.path.basename(src_video)),
        os.path.join("input", os.path.basename(src_video)),
        os.path.basename(src_video)
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return src_video

def preflight_export(project_state: dict, output_filepath: str = None) -> dict:
    """Performs validation checks before export starts:
    verifies source media, output path writability, overlay media presence,
    font availability, and audio source configuration.
    """
    import uuid
    errors = []
    warnings = []
    
    resolved_src = ""
    canonical = bool(project_state.get("canonical_timeline"))
    def check_picture(path, label):
        if os.path.splitext(path)[1].lower() in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"):
            if cv2.imread(path, cv2.IMREAD_COLOR) is None:
                errors.append(f"Source image could not be opened: {label}")
            return
        cap = None
        try:
            cap = cv2.VideoCapture(path)
            if not cap.isOpened():
                errors.append(f"Source video could not be opened: {label}")
            else:
                total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                if total_frames <= 0:
                    errors.append(f"Source video contains no playable frames ({total_frames}): {label}")
        except Exception as e:
            errors.append(f"Source video probing failed: {e}")
        finally:
            if cap is not None:cap.release()

    if canonical:
        # An embedded canonical timeline is authoritative. Its source catalog
        # and actual picture/audio/overlay references replace the old base-video
        # and BGM fields, which can legitimately remain stale after assembly.
        try:
            timeline = CanonicalTimeline.model_validate(migrate_timeline_dict(project_state["canonical_timeline"]))
            picture_ids = {item.media_id for item in timeline.track("video").items if item.enabled and item.media_id}
            referenced = {item.media_id for track in timeline.tracks for item in track.items if item.enabled and item.media_id}
            referenced.update(layer.source_media_id for layer in timeline.composition.layers if layer.enabled and layer.source_media_id)
            referenced.update(asset.source_media_id for asset in timeline.composition.derived_assets)
            for media_id in sorted(referenced):
                asset = timeline.media[media_id]
                try:
                    media_path = resolve_canonical_media(asset.resolver_uri)
                    if not os.path.isfile(media_path):raise FileNotFoundError(asset.resolver_uri)
                    if media_id in picture_ids:
                        if not resolved_src:resolved_src = media_path
                        check_picture(media_path, f"{asset.resolver_uri} ({media_id})")
                except (ValueError, OSError) as exc:
                    errors.append(f"Canonical timeline media not found or invalid: {asset.resolver_uri} ({media_id}): {exc}")
        except Exception as exc:
            errors.append(f"Canonical timeline validation failed: {exc}")
    else:
        video_cfg = project_state.get("video", {})
        raw_src = video_cfg.get("source_file") or project_state.get("video_path") or ""
        resolved_src = resolve_source_video(raw_src)
        if not os.path.exists(resolved_src):
            errors.append(f"Source video file not found: {raw_src}")
        else:check_picture(resolved_src, resolved_src)
            
    if output_filepath:
        out_dir = os.path.dirname(os.path.abspath(output_filepath))
        try:
            os.makedirs(out_dir, exist_ok=True)
            test_probe = os.path.join(out_dir, f".write_test_{uuid.uuid4().hex[:6]}.tmp")
            with open(test_probe, "wb") as f:
                f.write(b"ok")
            os.remove(test_probe)
        except Exception as e:
            errors.append(f"Output directory not writable ({out_dir}): {e}")

    # Check overlays
    overlays = [] if canonical else project_state.get("overlays", [])
    for ov in overlays:
        ov_type = ov.get("type", "image")
        if ov_type != "solid_color":
            file_name = ov.get("file", "")
            fpath = os.path.join("assets", file_name) if file_name else ""
            if not fpath or not os.path.exists(fpath):
                warnings.append(f"Overlay asset not found: '{file_name}' for overlay '{ov.get('name', 'Visual')}'")

    # Check fonts
    style = project_state.get("global_subtitle_style", {})
    font_name = style.get("font_family", "Georgia")
    resolved_font = resolve_font(font_name, size=20)
    if resolved_font is None:
        warnings.append(f"Requested font family '{font_name}' not found; fallback font will be used.")

    # Check BGM audio
    audio_cfg = project_state.get("audio", {})
    bgm_file = audio_cfg.get("bgm_file")
    bgm_vol = float(audio_cfg.get("bgm_volume", 0.37))
    if not canonical and bgm_vol > 0.001 and bgm_file:
        if not os.path.exists(bgm_file):
            warnings.append(f"BGM audio file '{bgm_file}' not found; export will proceed without background music.")

    # Advisory final-text review is independent of source/export admission.
    # Existing authored projects are not silently blocked by a new style rule.
    text_review = None
    try:
        from editing_core.caption_quality import inspect_text
        text_review = inspect_text(project_state)
        warnings.extend(f"Text {issue['target_id']}: {issue['message']}" for issue in text_review['issues'])
    except (ValueError, KeyError, OSError, TypeError) as exc:
        warnings.append(f"Final text review unavailable: {exc}")
    return {
        "text_review": text_review,
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "resolved_source": resolved_src
    }

def build_visual_postlayers(project_state, canonical_timeline, width, height, fps):
    # Preload & Optimize Overlays
    overlays_cfg = project_state.get("overlays", [])
    loaded_overlays = []
    try:
        for ov in overlays_cfg:
            ov_type = ov.get("type", "image")
            sf = int(ov["start"] * fps)
            ef = int(ov["end"] * fps)
            dur = ov["end"] - ov["start"]
            ff = max(1, int((0.12 if dur < 1.0 else 0.18) * fps))

            if ov_type == "solid_color":
                color_rgb = hex_to_rgb(ov.get("color", "#F7ACCA"))
                color_bgr = np.array([color_rgb[2], color_rgb[1], color_rgb[0]], dtype=np.uint8)
                solid_frame = np.full((height, width, 3), color_bgr, dtype=np.uint8)
                loaded_overlays.append({
                    "id": ov["id"],
                    "start_frame": sf,
                    "end_frame": ef,
                    "fade_frames": ff,
                    "type": "solid_color",
                    "bgr_frame": solid_frame,
                    "motion": "none"
                })
            else:
                _, overlay_item = canonical_timeline.item(ov["id"])
                if not overlay_item.media_id:
                    raise ValueError(f"Overlay has no registered media: {ov['id']}")
                fpath = resolve_canonical_media(canonical_timeline.media[overlay_item.media_id].resolver_uri)
                if not os.path.isfile(fpath):
                    raise FileNotFoundError(f"Overlay media missing: {fpath}")
                if os.path.exists(fpath):
                    # Detect whether file is a video stream
                    is_video = ov_type == "video" or fpath.lower().endswith((".mp4", ".mov", ".webm", ".avi", ".mkv"))
                    if is_video:
                        try:
                            vcap = cv2.VideoCapture(fpath)
                            if vcap.isOpened():
                                vfps = vcap.get(cv2.CAP_PROP_FPS) or fps
                                vtotal = int(vcap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
                                loaded_overlays.append({
                                    "id": ov["id"],
                                    "start_frame": sf,
                                    "end_frame": ef,
                                    "fade_frames": ff,
                                    "type": "video",
                                    "cap": vcap,
                                    "vfps": vfps,
                                    "total_frames": vtotal,
                                    "motion": ov.get("motion", "none")
                                })
                                continue
                        except Exception as e:
                            raise RuntimeError(f"Failed to load video overlay {fpath}: {e}") from e

                    try:
                        img = Image.open(fpath).convert("RGB")
                        iw, ih = img.size
                        if (iw / ih) > (width / height):
                            nw, nh = int(iw * (height / ih)), height
                        else:
                            nw, nh = width, int(ih * (width / iw))
                        img_resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
                        left = (nw - width) // 2
                        top = (nh - height) // 2
                        img_cropped = img_resized.crop((left, top, left + width, top + height))

                        loaded_overlays.append({
                            "id": ov["id"],
                            "start_frame": sf,
                            "end_frame": ef,
                            "fade_frames": ff,
                            "type": "image",
                            "pil_img": img_cropped,
                            "motion": ov.get("motion", "ken_burns")
                        })
                    except Exception as e:
                        raise RuntimeError(f"Failed to load image overlay {fpath}: {e}") from e

    except BaseException:
        for overlay in loaded_overlays:
            if overlay.get("cap") is not None:
                overlay["cap"].release()
        raise
    return loaded_overlays


def apply_visual_postlayer(base_frame, overlay_index, frame_idx, width, height, *, seek=False):
    active_ov = overlay_index.at(frame_idx)

    if active_ov is not None:
        sf = active_ov["start_frame"]
        ef = active_ov["end_frame"]
        ff = active_ov["fade_frames"]
        dur_frames = max(1, ef - sf)
        progress = (frame_idx - sf) / dur_frames

        if frame_idx < sf + ff:
            alpha = (frame_idx - sf) / ff
        elif frame_idx > ef - ff:
            alpha = (ef - frame_idx) / ff
        else:
            alpha = 1.0
        alpha = max(0.0, min(1.0, alpha))

        if active_ov["type"] == "solid_color":
            ov_bgr = active_ov["bgr_frame"]
        elif active_ov["type"] == "video":
            vcap = active_ov["cap"]
            if seek:
                played = 0
                for j, clock in enumerate(overlay_index.clocks):
                    end = overlay_index.clocks[j + 1] if j + 1 < len(overlay_index.clocks) else frame_idx + 1
                    if overlay_index.active[j] is active_ov and clock < frame_idx:
                        played += max(0, min(frame_idx, end) - clock)
                vcap.set(cv2.CAP_PROP_POS_FRAMES, played % active_ov["total_frames"])
            vret, vframe = vcap.read()
            if not vret:
                vcap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                vret, vframe = vcap.read()
            if vret and vframe is not None:
                vh, vw = vframe.shape[:2]
                if vw != width or vh != height:
                    ov_bgr = cv2.resize(vframe, (width, height), interpolation=cv2.INTER_LINEAR)
                else:
                    ov_bgr = vframe
            else:
                ov_bgr = base_frame
        else:
            if active_ov["motion"] == "ken_burns":
                zoom = 1.0 + (0.15 * progress)
                cw = int(width / zoom)
                ch = int(height / zoom)
                x1 = (width - cw) // 2
                y1 = (height - ch) // 2
                cropped = active_ov["pil_img"].crop((x1, y1, x1 + cw, y1 + ch))
                resized = cropped.resize((width, height), Image.Resampling.LANCZOS)
                ov_bgr = cv2.cvtColor(np.array(resized), cv2.COLOR_RGB2BGR)
            else:
                ov_bgr = cv2.cvtColor(np.array(active_ov["pil_img"]), cv2.COLOR_RGB2BGR)

        if alpha >= 0.999:
            cur_bgr = ov_bgr
        else:
            cur_bgr = cv2.addWeighted(ov_bgr, alpha, base_frame, 1.0 - alpha, 0)
    else:
        cur_bgr = base_frame

    return cur_bgr


def build_caption_postlayers(project_state, width, height, fps, heading_img=None):
    """Build the existing native text contract, shared by export and review.

    Callers supply final canonical enabled captions. Existing raster math and
    inclusive legacy frame intervals remain unchanged for old projects.
    """
    # Pre-render Subtitle & Heading Layers into Cached RGBA Matrices
    subtitles_cfg = project_state.get("subtitles", [])
    cached_sub_layers = []
    from performance_pipeline.raster_states import RasterStates,IntervalIndex
    caption_rasters=RasterStates()

    # Standalone Heading Layer (for frames with no subtitle)
    heading_layer_rgba = None
    if heading_img is not None:
        heading_layer_rgba = cv2.cvtColor(np.array(heading_img), cv2.COLOR_RGBA2BGRA)

    global_style = project_state.get("global_subtitle_style", {})

    designed_timeline = None
    designed_items = {}
    if any('caption_design_v1' in sub.get('style', {}) for sub in subtitles_cfg):
        from editing_core.adapters import legacy_state_to_timeline
        designed_timeline = legacy_state_to_timeline(project_state)
        designed_items = {item.item_id: item for track in designed_timeline.tracks if track.kind == 'caption' for item in track.items}
        from editing_core.caption_presentation import needs_presentation
        if needs_presentation([designed_items[sub['id']] for sub in subtitles_cfg]):
            from editing_core.caption_design_rendering import CaptionIndex, presentation_rows
            return CaptionIndex(presentation_rows(designed_timeline,width,height,caption_rasters,heading_img)), caption_rasters, heading_layer_rgba

    for sub in subtitles_cfg:
        if 'caption_design_v1' in sub.get('style', {}):
            from editing_core.caption_design_rendering import designed_row
            cached_sub_layers.append(designed_row(project_state, sub['id'], width, height, caption_rasters, heading_img,
                timeline=designed_timeline, item=designed_items[sub['id']]))
            continue
        sf = int(sub.get("start", 0.0) * fps)
        ef = int(sub.get("end", 0.0) * fps)
        if ef <= sf:
            continue

        style = sub.get("style", {})
        font_family = style.get("font_family") or global_style.get("font_family") or "Georgia"
        font_size = style.get("font_size") or global_style.get("font_size") or 95
        bold = style.get("bold") if "bold" in style else global_style.get("bold", False)
        italic = style.get("italic") if "italic" in style else global_style.get("italic", True)
        underline = style.get("underline") if "underline" in style else global_style.get("underline", False)
        text_color_hex = style.get("text_color") or global_style.get("text_color") or "#FFFFFF"
        pos_y = style.get("position_y") if "position_y" in style else global_style.get("position_y", 1050)
        align = style.get("align") or global_style.get("align") or "center"
        active_badge = style.get("active_badge") if "active_badge" in style else global_style.get("active_badge", False)
        highlight_color_hex = style.get("highlight_color") or global_style.get("highlight_color") or "#EB0F6E"

        uppercase = style.get("uppercase") if "uppercase" in style else global_style.get("uppercase", False)
        font = resolve_font(font_family, bold=bold, italic=italic, size=font_size)
        text = (sub.get("text") or "").strip()
        if uppercase:
            text = text.upper()
        if not text:
            continue

        text_color = hex_to_rgb(text_color_hex)
        highlight_color = hex_to_rgb(highlight_color_hex)
        words = copy.deepcopy(sub.get("words", []))
        if uppercase:
            for w in words:
                if "word" in w:
                    w["word"] = w["word"].upper()

        if active_badge and words:
            # Pre-render word-level karaoke states
            sub_cur_f = sf
            for w_idx, w in enumerate(words):
                w_sf = max(sf, int(w.get("start", sub["start"]) * fps))
                w_ef = min(ef, int(w.get("end", sub["end"]) * fps))

                # If there is an inactive pause gap before this word
                if w_sf > sub_cur_f:
                    inactive_mat = caption_rasters.defer(render_karaoke_image,
                        words, -1, font, pos_y, text_color, highlight_color,
                        width, height, align, heading_img
                    )
                    cached_sub_layers.append({
                        "start_frame": sub_cur_f,
                        "end_frame": w_sf - 1,
                        "bgra_matrix": inactive_mat
                    })

                if w_ef >= w_sf:
                    active_mat = caption_rasters.defer(render_karaoke_image,
                        words, w_idx, font, pos_y, text_color, highlight_color,
                        width, height, align, heading_img
                    )
                    cached_sub_layers.append({
                        "start_frame": w_sf,
                        "end_frame": w_ef,
                        "bgra_matrix": active_mat
                    })
                    sub_cur_f = w_ef + 1

            # If there is remaining time after the last word
            if sub_cur_f <= ef:
                trailing_mat = caption_rasters.defer(render_karaoke_image,
                    words, -1, font, pos_y, text_color, highlight_color,
                    width, height, align, heading_img
                )
                cached_sub_layers.append({
                    "start_frame": sub_cur_f,
                    "end_frame": ef,
                    "bgra_matrix": trailing_mat
                })
        else:
            # Standard subtitle with multi-line wrapping and optional underline
            bgra_matrix = caption_rasters.defer(render_standard_subtitle_image,
                text, font, pos_y, text_color, underline,
                width, height, align, heading_img
            )
            cached_sub_layers.append({
                "start_frame": sf,
                "end_frame": ef,
                "bgra_matrix": bgra_matrix
            })

    if any('designed_cue' in row for row in cached_sub_layers):
        from editing_core.caption_design_rendering import CaptionIndex
        return CaptionIndex(cached_sub_layers), caption_rasters, heading_layer_rgba
    return IntervalIndex(cached_sub_layers), caption_rasters, heading_layer_rgba


def export_project(project_state, output_filepath, progress_callback=None, cancel_check=None,
                   temp_dir=None, canonical_timeline=None, preferred_backend=None, reader_factory=None, audio_provider=None, metrics=None, stage_callback=None):
    """Publish only a completed export; keep all intermediate files job-local."""
    import tempfile
    destination = os.path.abspath(output_filepath)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    with process_scope(cancel_check), tempfile.TemporaryDirectory(prefix=".neptune_export_", dir=os.path.dirname(destination)) as work:
        staged = os.path.join(work, os.path.basename(destination))
        _export_project(project_state, staged, progress_callback, cancel_check,
                        work, canonical_timeline, preferred_backend, reader_factory, audio_provider, metrics, stage_callback)
        if cancel_check and cancel_check():
            raise RuntimeError("Export cancelled by user")
        timeline = canonical_timeline
        if timeline is None:
            from editing_core.adapters import legacy_state_to_timeline
            timeline = legacy_state_to_timeline(project_state)
        if timeline is not None:
            check = cv2.VideoCapture(staged)
            try:
                count = int(check.get(cv2.CAP_PROP_FRAME_COUNT))
                expected = output_frame_count(timeline.duration_us, timeline.fps_num, timeline.fps_den)
                if not check.isOpened() or count != expected:
                    raise RuntimeError(f"Export frame count mismatch: {count} != {expected}; output not published")
                if abs(check.get(cv2.CAP_PROP_FPS) - timeline.fps_num/timeline.fps_den) > 1e-5:
                    raise RuntimeError("Export frame rate differs from the canonical clock; output not published")
            finally:
                check.release()
        os.replace(staged, destination)
    return output_filepath


def _export_project(project_state, output_filepath, progress_callback=None, cancel_check=None, temp_dir=None, canonical_timeline=None, preferred_backend=None, reader_factory=None, audio_provider=None, metrics=None, stage_callback=None):
    start_time = time.time()
    metrics=metrics if metrics is not None else {}
    metrics.update(frame_seconds=0.,encode_pipe_wait_seconds=0.)
    if stage_callback:stage_callback('setup')
    if project_state.get("fx_config"):
        raise ValueError("Legacy fx_config effects are unsupported by the shared compositor; export stopped to avoid losing saved effects")
    # Legacy projects are adapted in memory; all exports use one timeline clock.
    from editing_core.adapters import legacy_state_to_timeline, timeline_to_legacy_state
    if canonical_timeline is None:
        canonical_timeline = legacy_state_to_timeline(project_state)
    project_state = timeline_to_legacy_state(canonical_timeline, project_state)
    for kind, key in (("caption", "subtitles"), ("overlay", "overlays")):
        track = canonical_timeline.track(kind)
        enabled = {item.item_id for item in track.items if item.enabled and not track.muted}
        project_state[key] = [item for item in project_state[key] if item["id"] in enabled]
    from editing_core.caption_annotations import validate_media as validate_caption_audio
    caption_track=canonical_timeline.track('caption')
    validate_caption_audio(canonical_timeline,resolve_canonical_media,
        {i.item_id for i in caption_track.items if i.enabled and not caption_track.muted})
    video_cfg = project_state.get("video", {})
    src_video = resolve_source_video(video_cfg.get("source_file") or project_state.get("video_path") or "")
    timeline_reader = None
    if canonical_timeline is None and project_state.get("canonical_timeline"):
        canonical_timeline = CanonicalTimeline.model_validate(migrate_timeline_dict(project_state["canonical_timeline"]))
    if canonical_timeline is not None:
        primary_clips = canonical_timeline.track("video").items
        if primary_clips:
            src_video = resolve_canonical_media(canonical_timeline.media[primary_clips[0].media_id].resolver_uri)

    if not os.path.exists(src_video):
        raise FileNotFoundError(f"Source video not found: {src_video}")

    from editing_core.export_validation import validate_source_endpoints
    preflight_start=time.perf_counter()
    metrics['source_endpoints_checked']=validate_source_endpoints(canonical_timeline,resolve_canonical_media,cancel_check)
    metrics['decode_preflight_seconds']=time.perf_counter()-preflight_start

    if project_state.get('color_grading', {}).get('curated'):
        from editing_knowledge_base.color_grading.curated_director import validate_render_media
        validate_render_media(project_state['color_grading'], src_video, canonical_timeline)

    # Resolve Render Backend (Auto / GPU / Hybrid / CPU)
    req_backend = preferred_backend or project_state.get("render_config", {}).get("backend", render_backend.BACKEND_AUTO)
    resolved_backend, reason = render_backend.resolve_render_backend(req_backend, project_state)
    print(f"[ExportEngine] Active Backend: {resolved_backend.upper()} ({reason})")

    gpu_caps = render_backend.check_renderer_capabilities(project_state)

    # 1. Direct GPU Hardware Accelerated Filtergraph
    if resolved_backend in (render_backend.BACKEND_ACCELERATED, render_backend.BACKEND_GPU):
        if gpu_caps.get("accelerated_compatible", False) and (canonical_timeline is not None or project_state.get("canonical_timeline")):
            try:
                from editing_core.accelerated_timeline_renderer import render_accelerated_project
                return render_accelerated_project(
                    project_state,
                    output_filepath,
                    canonical_timeline=canonical_timeline,
                    preferred_backend=resolved_backend,
                    progress_callback=progress_callback,
                    cancel_check=cancel_check,
                )
            except Exception as e:
                print(f"[ExportEngine] Hardware Accelerated Renderer error: {e}. Gracefully falling back to CPU/Hybrid engine...")

        elif gpu_caps.get("gpu_compositor_compatible", False):
            try:
                cloned_state = dict(project_state)
                cloned_state["video_path"] = src_video
                return gpu_compositor.render_gpu_composite_project(
                    cloned_state, output_filepath, progress_callback=progress_callback
                )
            except Exception as e:
                print(f"[ExportEngine] GPU Compositor error: {e}. Gracefully falling back to CPU/Hybrid engine...")

    cap = cv2.VideoCapture(src_video)
    if not cap.isOpened():
        raise RuntimeError(f"Could not open source video: {src_video}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    duration = total_frames / fps
    if canonical_timeline is not None:
        fps = canonical_timeline.fps_num / canonical_timeline.fps_den
        tl_dur = canonical_timeline.duration_us / 1_000_000.0
        if tl_dur <= 0:
            raise ValueError("Cannot export an empty canonical timeline")
        duration = tl_dur
        total_frames = output_frame_count(canonical_timeline.duration_us, canonical_timeline.fps_num, canonical_timeline.fps_den)
        width, height = output_dimensions(canonical_timeline, project_state, (width, height))
        if width%2 or height%2:raise ValueError('H264 export requires even canvas dimensions; choose an even output width and height')
        if reader_factory:
            timeline_reader=reader_factory(canonical_timeline,resolve_canonical_media,width,height)
        else:
            from performance_pipeline.gpu_color import GPUColor
            direct_cpu=GPUColor(False)
            timeline_reader=TimelineFrameReader(canonical_timeline,resolve_canonical_media,width,height,decode_backend='pts',color_executor=direct_cpu)

    heading_img = create_heading_banner(width, height, project_state.get("heading", {}))

    # Initialize Fast Color Grading Processor if configured
    if canonical_timeline is not None:
        from sequence_color.contracts import validate_stack
        validate_stack(project_state,canonical_timeline)
    cg_cfg = project_state.get("color_grading", {})
    color_processor = None
    source_color_profile = None
    try:
        from media_probe import probe_video_color_profile
        source_color_profile = probe_video_color_profile(src_video, user_override=cg_cfg.get("input_profile"))
    except Exception as e:
        print(f"[ExportEngine] Media probe note: {e}")

    if cg_cfg.get("enabled", False) or (isinstance(cg_cfg.get("preset"), str) and cg_cfg.get("preset") not in ("", "none", "identity")):
        try:
            from editing_knowledge_base.color_grading.color_engine import FastColorGradeProcessor
            color_processor = FastColorGradeProcessor(cg_cfg, source_profile=source_color_profile, width=width, height=height)
            if color_processor.is_identity:
                color_processor = None
            else:
                print(f"[ExportEngine] Fast Color Grading Enabled: {cg_cfg.get('preset', 'custom')}")
        except Exception as e:
            if cg_cfg.get('curated'):
                raise ValueError(f'Curated color grade cannot render: {e}') from e
            print(f"[ExportEngine] Warning: Could not initialize FastColorGradeProcessor: {e}")
            color_processor = None

    loaded_overlays = build_visual_postlayers(project_state, canonical_timeline, width, height, fps)
    subtitle_index, caption_rasters, heading_layer_rgba = build_caption_postlayers(
        project_state, width, height, fps, heading_img)
    from performance_pipeline.raster_states import IntervalIndex
    overlay_index = IntervalIndex(loaded_overlays)
    # Start Video Render via rawvideo FFmpeg pipe with auto-detected hardware encoder
    import uuid
    export_temp_dir = temp_dir or os.path.dirname(os.path.abspath(output_filepath)) or "."
    os.makedirs(export_temp_dir, exist_ok=True)
    temp_video = os.path.join(export_temp_dir, f"temp_silent_{uuid.uuid4().hex[:8]}.mp4")
    if os.path.exists(temp_video):
        try:
            os.remove(temp_video)
        except Exception:
            pass

    preferred_enc = "libx264" if resolved_backend == render_backend.BACKEND_CPU else project_state.get("render_config", {}).get("encoder")
    out_prof = cg_cfg.get("output_profile", "sdr_rec709")
    if out_prof == "hdr_hlg":
        color_meta = {
            "color_primaries": "bt2020",
            "color_trc": "arib-std-b67",
            "colorspace": "bt2020nc",
            "color_range": "tv"
        }
    elif out_prof == "hdr_pq":
        color_meta = {
            "color_primaries": "bt2020",
            "color_trc": "smpte2084",
            "colorspace": "bt2020nc",
            "color_range": "tv"
        }
    else:
        color_meta = {
            "color_primaries": "bt709",
            "color_trc": "bt709",
            "colorspace": "bt709",
            "color_range": "tv"
        }

    interpreted_input = bool(canonical_timeline is not None and any(
        clip.enabled and clip.properties.get("source_normalization")
        for clip in canonical_timeline.track("video").items))
    input_options = {"decoded_rec709_input": True} if interpreted_input else {}
    ffmpeg_cmd, active_enc = hw_encoder.build_rawvideo_pipe_cmd(
        temp_video, width, height, (f"{canonical_timeline.fps_num}/{canonical_timeline.fps_den}" if canonical_timeline is not None else fps), preferred_encoder=preferred_enc, color_metadata=color_meta, **input_options
    )
    is_hw = hw_encoder.is_hardware_accelerated(active_enc)
    print(f"[ExportEngine] Video Encoder: {active_enc} (Hardware Accelerated: {is_hw})")

    try:
        proc = owned_popen(ffmpeg_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except Exception as e:
        print(f"[ExportEngine] Warning: Failed to spawn {active_enc}: {e}. Falling back to libx264...")
        ffmpeg_cmd, active_enc = hw_encoder.build_rawvideo_pipe_cmd(
            temp_video, width, height, (f"{canonical_timeline.fps_num}/{canonical_timeline.fps_den}" if canonical_timeline is not None else fps), preferred_encoder="libx264", color_metadata=color_meta, **input_options
        )
        proc = owned_popen(ffmpeg_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    frame_idx = 0
    from performance_pipeline.encoder_pipe import EncoderPipe
    pipe=EncoderPipe(proc);last_progress=time.monotonic()
    metrics['setup_seconds']=time.time()-start_time
    metrics['encoder']=active_enc

    try:
        if stage_callback:stage_callback('pictures')
        while True:
            if cancel_check and cancel_check():
                try:
                    terminate_tree(proc)
                except Exception:
                    pass
                if os.path.exists(temp_video):
                    try:
                        os.remove(temp_video)
                    except Exception:
                        pass
                raise RuntimeError("Export cancelled by user")

            if canonical_timeline is not None:
                if frame_idx >= total_frames:
                    break
                output_us = output_frame_time_us(frame_idx, canonical_timeline.fps_num, canonical_timeline.fps_den)
                metrics['last_output_frame']=frame_idx;metrics['last_output_us']=output_us
                frame_start=time.perf_counter()
                base_frame = timeline_reader.read(output_us)
                metrics['frame_seconds']+=time.perf_counter()-frame_start
            else:
                ret, base_frame = cap.read()
                if not ret:
                    break

            post_start=time.perf_counter()
            # Shared saved global colour, including reference-profile paths.
            if color_processor is not None:
                base_frame = color_processor.process_bgr(base_frame)

            # 1. Active Visual Overlay
            cur_bgr = apply_visual_postlayer(base_frame, overlay_index, frame_idx, width, height)

            # 2. Fast Alpha Blend Pre-Rendered Subtitles & Heading
            active_sub = subtitle_index.at(frame_idx)

            if active_sub is not None:
                cur_bgr = fast_alpha_blend(cur_bgr, caption_rasters.resolve(active_sub["bgra_matrix"]))
            elif heading_layer_rgba is not None:
                cur_bgr = fast_alpha_blend(cur_bgr, heading_layer_rgba)

            metrics['legacy_post_seconds']=metrics.get('legacy_post_seconds',0)+time.perf_counter()-post_start
            metrics['caption_raster_bytes']=caption_rasters.bytes
            try:
                pipe_start=time.perf_counter()
                pipe.write(cur_bgr.tobytes())
                metrics['encode_pipe_wait_seconds']+=time.perf_counter()-pipe_start
            except (BrokenPipeError, IOError) as e:
                # If hardware encoder failed on initial frame, transparently fallback to CPU libx264
                if frame_idx == 0 and hw_encoder.is_hardware_accelerated(active_enc):
                    print(f"[ExportEngine] Hardware encoder {active_enc} failed on initial frame. Falling back to CPU libx264...")
                    try:
                        terminate_tree(proc)
                    except Exception:
                        pass
                    pipe.finish(cancel_check=cancel_check)
                    ffmpeg_cmd, active_enc = hw_encoder.build_rawvideo_pipe_cmd(
                        temp_video, width, height, (f"{canonical_timeline.fps_num}/{canonical_timeline.fps_den}" if canonical_timeline is not None else fps), preferred_encoder="libx264", color_metadata=color_meta, **input_options
                    )
                    proc = owned_popen(ffmpeg_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                    pipe=EncoderPipe(proc);metrics['encoder']=active_enc;metrics['encoder_fallback']='initial hardware pipe failure'
                    pipe.write(cur_bgr.tobytes())
                else:
                    if proc.stdin and not proc.stdin.closed:
                        try:proc.stdin.close()
                        except OSError:pass
                    err_bytes=pipe.finish(cancel_check=cancel_check)
                    err_msg = err_bytes.decode('utf-8', errors='replace') if err_bytes else str(e)
                    raise RuntimeError(f"FFmpeg rawvideo encoder ({active_enc}) closed unexpectedly: {err_msg}")

            frame_idx += 1

            if progress_callback and (frame_idx % max(1,int(fps * 3)) == 0 or frame_idx == total_frames or time.monotonic()-last_progress>=2):
                pct = min(99,(frame_idx / total_frames) * 100)
                progress_callback(pct)
                last_progress=time.monotonic()

    finally:
        cap.release()
        if timeline_reader is not None:
            timeline_reader.release()
        if 'direct_cpu' in locals():direct_cpu.close()
        for ov in loaded_overlays:
            if ov.get("type") == "video" and ov.get("cap"):
                try:
                    ov["cap"].release()
                except Exception:
                    pass
        if proc.stdin:
            try:
                proc.stdin.close()
            except Exception:
                pass
        if stage_callback:stage_callback('encoder')
        drain_start=time.perf_counter()
        try:
            stderr_bytes = pipe.finish(cancel_check=cancel_check)
        finally:
            metrics['encoder_drain_seconds']=time.perf_counter()-drain_start
        if proc.returncode != 0:
            err_msg = stderr_bytes.decode('utf-8', errors='replace') if stderr_bytes else f"exit code {proc.returncode}"
            raise RuntimeError(f"FFmpeg rawvideo encoding failed (code {proc.returncode}): {err_msg}")

    # 3. Audio Mixing (Voice + BGM)
    if canonical_timeline is not None:
        from editing_core.rendering import render_canonical_audio
        if stage_callback:stage_callback('audio')
        audio_start=time.perf_counter()
        soundtrack = (audio_provider or render_canonical_audio)(canonical_timeline, export_temp_dir, resolve_canonical_media)
        metrics['audio_wait_or_render_seconds']=time.perf_counter()-audio_start
        command = [ffmpeg_executable(), "-v", "error", "-y", "-i", temp_video]
        if soundtrack:
            command += ["-i", soundtrack, "-map", "0:v:0", "-map", "1:a:0", "-af", "apad",
                        "-c:a", "aac", "-b:a", "192k", "-t", f"{frame_idx/fps:.12f}"]
        else:
            command += ["-an"]
        command += ["-c:v", "copy", "-movflags", "+faststart", output_filepath]
        if stage_callback:stage_callback('mux')
        mux_start=time.perf_counter()
        result = owned_run(command, capture_output=True)
        metrics['mux_seconds']=time.perf_counter()-mux_start
        if result.returncode:
            raise RuntimeError(f"Canonical audio mux failed: {result.stderr.decode(errors='replace')[-2000:]}")
        return output_filepath

    audio_cfg = project_state.get("audio", {})
    bgm_file = audio_cfg.get("bgm_file")
    bgm_vol = max(0.0, float(audio_cfg.get("bgm_volume", 0.37)))
    voice_vol = max(0.0, float(audio_cfg.get("voice_volume", 1.0)))
    bgm_loop = bool(audio_cfg.get("bgm_loop", True))
    fade_in = max(0.0, float(audio_cfg.get("fade_in", 0.5)))
    fade_out = max(0.0, float(audio_cfg.get("fade_out", 1.8)))
    bgm_offset = max(0.0, float(audio_cfg.get("bgm_start_offset", 0.0)))

    fade_out_st = max(0.0, duration - min(fade_out, duration * 0.5))
    fade_out_dur = min(fade_out, duration * 0.5)

    voice_source = src_video
    timeline_voice = None
    has_src_audio = check_has_audio(src_video)
    has_bgm = bool(bgm_file and os.path.exists(bgm_file) and bgm_vol > 0.001)
    use_voice = bool(has_src_audio and voice_vol > 0.001)

    os.makedirs(os.path.dirname(output_filepath) or ".", exist_ok=True)

    loop_expr = "aloop=loop=-1:size=2147483647," if bgm_loop else ""
    bgm_in_args = ["-ss", f"{bgm_offset:.3f}"] if bgm_offset > 0.001 else []

    if use_voice and has_bgm:
        filter_str = (
            f"[1:a]{loop_expr}volume={bgm_vol:.3f},"
            f"afade=t=in:st=0:d={fade_in:.2f},afade=t=out:st={fade_out_st:.2f}:d={fade_out_dur:.2f}[bg];"
            f"[2:a]volume={voice_vol:.3f}[vox];"
            "[vox][bg]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[aout]"
        )
        mux_cmd = [
            ffmpeg_executable(), "-y",
            "-i", temp_video,
            *bgm_in_args,
            "-i", bgm_file,
            "-i", voice_source,
            "-filter_complex", filter_str,
            "-map", "0:v:0",
            "-map", "[aout]",
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            "-shortest",
            output_filepath
        ]
    elif has_bgm and not use_voice:
        filter_str = (
            f"[1:a]{loop_expr}volume={bgm_vol:.3f},"
            f"afade=t=in:st=0:d={fade_in:.2f},afade=t=out:st={fade_out_st:.2f}:d={fade_out_dur:.2f}[bg]"
        )
        mux_cmd = [
            ffmpeg_executable(), "-y",
            "-i", temp_video,
            *bgm_in_args,
            "-i", bgm_file,
            "-filter_complex", filter_str,
            "-map", "0:v:0",
            "-map", "[bg]",
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            "-shortest",
            output_filepath
        ]
    elif use_voice and not has_bgm:
        if abs(voice_vol - 1.0) > 0.001:
            mux_cmd = [
                ffmpeg_executable(), "-y",
                "-i", temp_video,
                "-i", voice_source,
                "-filter_complex", f"[1:a]volume={voice_vol:.3f}[vox]",
                "-map", "0:v:0",
                "-map", "[vox]",
                "-c:v", "copy",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", "+faststart",
                "-shortest",
                output_filepath
            ]
        else:
            mux_cmd = [
                ffmpeg_executable(), "-y",
                "-i", temp_video,
                "-i", voice_source,
                "-map", "0:v:0",
                "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", "+faststart",
                "-shortest",
                output_filepath
            ]
    else:
        # Both voice and BGM muted or absent -> silent MP4
        mux_cmd = [
            ffmpeg_executable(), "-y",
            "-i", temp_video,
            "-c:v", "copy",
            "-an",
            "-movflags", "+faststart",
            output_filepath
        ]

    # Audio encoder padding or a short source must never truncate the video clock.
    if use_voice or has_bgm:
        mux_cmd = [arg for arg in mux_cmd if arg != "-shortest"]
        if "-filter_complex" in mux_cmd:
            index = mux_cmd.index("-filter_complex") + 1
            label = mux_cmd[mux_cmd.index("-map", mux_cmd.index("-map") + 1) + 1]
            mux_cmd[index] += f";{label}apad[a_padded]"
            mux_cmd[mux_cmd.index(label, index + 1)] = "[a_padded]"
        else:
            mux_cmd[-1:-1] = ["-af", "apad"]
        mux_cmd[-1:-1] = ["-t", f"{frame_idx / fps:.12f}"]
    try:
        mux_res = owned_run(mux_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if mux_res.returncode != 0:
            raise RuntimeError(f"FFmpeg audio muxing failed (code {mux_res.returncode}): {mux_res.stderr}")
    finally:
        if os.path.exists(temp_video):
            try:
                os.remove(temp_video)
            except Exception:
                pass
        if timeline_voice and os.path.exists(timeline_voice):
            try:
                os.remove(timeline_voice)
            except Exception:
                pass

    if not os.path.exists(output_filepath) or os.path.getsize(output_filepath) == 0:
        raise RuntimeError(f"Export output file was not created or is empty: {output_filepath}")

    return output_filepath

# Canonical alias
export_video = export_project
