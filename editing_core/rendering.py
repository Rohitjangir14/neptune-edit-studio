"""Shared canonical timeline semantics for preview/export adapters."""

from __future__ import annotations

import os
import subprocess
import uuid
import hashlib
import time
from typing import Callable, Dict, Optional

import cv2
import numpy as np

from .composition import CompositionRenderer, LayerType
from .models import CanonicalTimeline
from ffmpeg_runtime import ffmpeg_executable
from .timebase import source_frame_index


def output_dimensions(timeline, state, fallback=(1080, 1920)):
    """Use one saved canvas contract for export, planning and server preview."""
    output = timeline.output_settings if timeline is not None else {}
    video = state.get("video", {})
    width = int(output.get("width") or video.get("width") or fallback[0])
    height = int(output.get("height") or video.get("height") or fallback[1])
    if width <= 0 or height <= 0:
        raise ValueError("Output canvas dimensions must be positive")
    return width, height


def apply_transform(frame: np.ndarray, transform, width: int, height: int, framing_mode: str = "COVER", *, mask_plane: bool = False) -> np.ndarray:
    """Applies crop, aspect-preserving framing (COVER/CONTAIN/AUTO_REFRAME/MANUAL), and uniform transform.

    Invariants:
    1. NEVER resizes non-uniformly. Source aspect ratio is preserved at all times.
    2. Vertical source into vertical canvas retains full frame.
    3. Landscape source into vertical canvas defaults to aspect-preserving COVER/crop.
    4. CONTAIN mode uniformly scales to fit inside canvas with aesthetic blurred background fill.
    5. User transform scale/pan is applied uniformly on top of the framed base.
    """
    if frame is None or frame.size == 0:
        return np.zeros((height, width, 3), dtype=np.uint8)

    scale = float(transform.scale) if transform and hasattr(transform, "scale") else 1.0
    x = float(transform.x) if transform and hasattr(transform, "x") else 0.0
    y = float(transform.y) if transform and hasattr(transform, "y") else 0.0
    crop = getattr(transform, "crop", None) if transform else None

    # 1. Apply normalized crop margins if specified
    if crop:
        source_h, source_w = frame.shape[:2]
        left = max(0, min(source_w - 1, int(round(source_w * float(crop.get("left", 0.0))))))
        right = max(left + 1, min(source_w, source_w - int(round(source_w * float(crop.get("right", 0.0))))))
        top = max(0, min(source_h - 1, int(round(source_h * float(crop.get("top", 0.0))))))
        bottom = max(top + 1, min(source_h, source_h - int(round(source_h * float(crop.get("bottom", 0.0))))))
        frame = frame[top:bottom, left:right]

    fh, fw = frame.shape[:2]
    cur_aspect = fw / max(1, fh)
    target_aspect = width / max(1, height)

    # 2. Aspect-preserving base composition
    if framing_mode == "CONTAIN":
        # Uniform fit inside (width, height)
        fit_scale = min(width / max(1, fw), height / max(1, fh))
        fit_w = max(1, int(round(fw * fit_scale)))
        fit_h = max(1, int(round(fh * fit_scale)))
        resized_fit = cv2.resize(frame, (fit_w, fit_h), interpolation=cv2.INTER_LINEAR)

        # Aesthetic blurred background fill (downsample -> blur -> upscale)
        small_w = max(1, width // 4)
        small_h = max(1, height // 4)
        inv_scale = min(fw / width, fh / height)
        crop_w = max(1, min(fw, int(round(width * inv_scale))))
        crop_h = max(1, min(fh, int(round(height * inv_scale))))
        cx = max(0, (fw - crop_w) // 2)
        cy = max(0, (fh - crop_h) // 2)
        src_slice = frame[cy:cy+crop_h, cx:cx+crop_w]

        small_slice = cv2.resize(src_slice, (small_w, small_h), interpolation=cv2.INTER_LINEAR)
        small_blurred = cv2.GaussianBlur(small_slice, (19, 19), 0)
        small_dimmed = (small_blurred.astype(np.float32) * 0.45).astype(np.uint8)
        bg_dimmed = cv2.resize(small_dimmed, (width, height), interpolation=cv2.INTER_LINEAR)
        if mask_plane:
            # Synthetic CONTAIN ambience is background, never subject alpha.
            bg_dimmed = np.zeros_like(bg_dimmed)

        # Place sharp fit frame in center
        offset_x = (width - fit_w) // 2
        offset_y = (height - fit_h) // 2
        bg_dimmed[offset_y:offset_y+fit_h, offset_x:offset_x+fit_w] = resized_fit
        base_frame = bg_dimmed
    else:
        # COVER / AUTO_REFRAME / matching aspect:
        if abs(cur_aspect - target_aspect) < 1e-3:
            # Aspect ratio matches target: uniform resize to (width, height)
            base_frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_LINEAR) if (fw != width or fh != height) else frame
        else:
            # Aspect ratio differs: uniform COVER with center crop to (width, height)
            cov_scale = max(width / max(1, fw), height / max(1, fh))
            cov_w = max(width, int(round(fw * cov_scale)))
            cov_h = max(height, int(round(fh * cov_scale)))
            cov_resized = cv2.resize(frame, (cov_w, cov_h), interpolation=cv2.INTER_LINEAR)
            cov_cx = (cov_w - width) // 2
            cov_cy = (cov_h - height) // 2
            base_frame = cov_resized[cov_cy:cov_cy+height, cov_cx:cov_cx+width]

    # 3. Apply user zoom/pan transform (scale, x, y) uniformly
    if abs(scale - 1.0) < 1e-6 and abs(x) < 1e-6 and abs(y) < 1e-6:
        return base_frame

    # Uniform scale on both dimensions
    scaled_w = max(1, int(round(width * scale)))
    scaled_h = max(1, int(round(height * scale)))
    scaled_content = cv2.resize(base_frame, (scaled_w, scaled_h), interpolation=cv2.INTER_LINEAR)

    canvas = np.zeros((height, width, 3), dtype=np.uint8)
    left_offset = int((width - scaled_w) / 2 + x * width / 2)
    top_offset = int((height - scaled_h) / 2 + y * height / 2)

    src_x = max(0, -left_offset)
    src_y = max(0, -top_offset)
    dst_x = max(0, left_offset)
    dst_y = max(0, top_offset)
    copy_w = min(scaled_w - src_x, width - dst_x)
    copy_h = min(scaled_h - src_y, height - dst_y)

    if copy_w > 0 and copy_h > 0:
        canvas[dst_y:dst_y+copy_h, dst_x:dst_x+copy_w] = scaled_content[src_y:src_y+copy_h, src_x:src_x+copy_w]
    return canvas


class TimelineFrameReader:
    def __init__(self, timeline: CanonicalTimeline, resolve_media: Callable[[str], str], width: int, height: int, *, decode_backend="pts", color_executor=None, composition_executor=None, cancel=None):
        self.timeline = timeline
        self.resolve_media = resolve_media
        self.width = width
        self.height = height
        self.sequence_profiles = {}
        self.sequence_source_hashes = {}
        self.grade_cache = {}
        self.normalization_cache = {}
        self.color_executor=color_executor
        if decode_backend not in ('opencv','pts'):raise ValueError('Unknown source decoder')
        self.decode_backend=decode_backend
        self.pts_decoders={}
        self.timings={'decode_seconds':0.,'transform_seconds':0.,'color_seconds':0.}
        self.decoder_stats={'decoded_frames':0,'seeks':0,'backend':'CPU indexed PTS','threads_per_decoder':min(8,os.cpu_count() or 2)}
        if any(layer.content.get('typography_v1',{}).get('lyric') for layer in timeline.composition.layers):
            from typography_intelligence.contracts import validate_media
            validate_media(timeline, resolve_media)
        from .caption_editing import validate_bound_media
        validate_bound_media(timeline, resolve_media)
        from .source_normalization import validate_media
        self.source_normalizations=validate_media(timeline,resolve_media)
        self.captures: Dict[str, cv2.VideoCapture] = {}
        self.fps_map: Dict[str, float] = {}
        self.presentation_times = {}
        self.cur_frame_idx: Dict[str, int] = {}
        self.next_frame_idx: Dict[str, int] = {}
        self.last_clip_id: Dict[str, Optional[str]] = {}
        self.last_source_us: Dict[str, int] = {}
        self.images: Dict[str, np.ndarray] = {}
        self.last_frames: Dict[str, np.ndarray] = {}
        self.compositor = CompositionRenderer(width, height, executor=composition_executor, cancel=cancel) if timeline.composition.layers else None
        from temporal_masking.composition import SourceOcclusion,is_occluder
        self.source_occlusion = SourceOcclusion(timeline,resolve_media,width,height) if any(is_occluder(l) for l in timeline.composition.layers) else None
        self.transition_masks = None
        if any(effect.enabled and effect.family=='occlusion_reveal' for effect in timeline.composition.transitions):
            from temporal_masking.transition import TransitionMaskResolver
            self.transition_masks = TransitionMaskResolver(timeline,resolve_media,width,height)

    def _sequence_grade(self,frame,clip,source_us=None,output_us=None):
        start=time.perf_counter()
        try:return self._sequence_grade_impl(frame,clip,source_us,output_us)
        finally:self.timings['color_seconds']+=time.perf_counter()-start

    def _transform_frame(self,frame,transform,width,height,framing_mode):
        start=time.perf_counter()
        try:return apply_transform(frame,transform,width,height,framing_mode)
        finally:self.timings['transform_seconds']+=time.perf_counter()-start

    def _graded_picture(self,frame,clip,source_us,output_us=None):
        mode=clip.properties.get('framing_mode','COVER')
        if clip.properties.get('sequence_color',{}).get('vnext'):
            return self._transform_frame(self._sequence_grade(frame,clip,source_us,output_us),clip.transform,self.width,self.height,mode)
        framed=self._transform_frame(frame,clip.transform,self.width,self.height,mode)
        return self._sequence_grade(self._normalize_source(framed,clip),clip,source_us,output_us)

    def _normalize_source(self,frame,clip):
        binding=self.source_normalizations.get(clip.item_id)
        if binding is None:return frame
        from .source_normalization import normalize
        start=time.perf_counter()
        try:
            key=(frame.shape,hashlib.sha256(frame.tobytes()).digest(),binding.model_dump_json())
            if key not in self.normalization_cache:
                if len(self.normalization_cache)>=2:self.normalization_cache.pop(next(iter(self.normalization_cache)))
                self.normalization_cache[key]=normalize(frame,binding)
            return self.normalization_cache[key].copy()
        finally:self.timings['color_seconds']+=time.perf_counter()-start

    def _sequence_grade_impl(self, frame, clip,source_us=None,output_us=None):
        raw=clip.properties.get('sequence_color')
        if not raw or not raw.get('enabled',True) or raw.get('strength',1)==0:return frame
        from sequence_color.contracts import Grade
        from sequence_color.processing import process
        if clip.item_id not in self.sequence_profiles:
            from .provenance import content_sha256
            grade=Grade.model_validate(raw)
            from color_vnext.progression import validate_music
            validate_music(self.timeline,grade.progression,self.resolve_media)
            path=self.resolve_media(self.timeline.media[clip.media_id].resolver_uri)
            if os.path.isfile(path):
                stat=os.stat(path);identity=(path,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)
            else:identity=(path,None)  # content_sha256 still rejects absent real media
            if identity not in self.sequence_source_hashes:self.sequence_source_hashes[identity]=content_sha256(path)
            if self.sequence_source_hashes[identity]!=grade.source_sha256:raise ValueError('Sequence color source bytes changed; re-analyze')
            self.sequence_profiles[clip.item_id]=grade
        grade=self.sequence_profiles[clip.item_id]
        from color_vnext.progression import effective_grade
        grade=effective_grade(grade,output_us)
        masks=[]
        if grade.vnext is not None and grade.vnext.locals:
            if source_us is None:raise ValueError('Local color requires canonical source time')
            from color_vnext.masks import MaskResolver
            if not hasattr(self,'color_masks'):self.color_masks=MaskResolver(self.resolve_media)
            path=self.resolve_media(self.timeline.media[clip.media_id].resolver_uri)
            masks=self.color_masks.arrays(grade,clip.media_id,path,source_us,frame.shape[:2])
        # Exact input bytes, shape and all grade controls. This also recognizes
        # duplicated video frames; never infer stillness from a filename/genre.
        key=(frame.shape,hashlib.sha256(frame.tobytes()).digest(),grade.model_dump_json(),tuple(hashlib.sha256(a.tobytes()).digest() for a in masks))
        if key not in self.grade_cache:
            if len(self.grade_cache)>=2:self.grade_cache.pop(next(iter(self.grade_cache)))
            self.grade_cache[key]=self.color_executor.process(frame,grade,local_masks=masks) if self.color_executor and grade.vnext is not None else self.color_executor.process(frame,grade) if self.color_executor else process(frame,grade,local_masks=masks)
        return self.grade_cache[key].copy()

    def _capture_frame(self,path,source_us,clip_id=None):
        start=time.perf_counter()
        try:return self._capture_frame_impl(path,source_us,clip_id)
        finally:self.timings['decode_seconds']+=time.perf_counter()-start

    def _close_pts(self,decoder):
        self.decoder_stats['decoded_frames']+=decoder.decoded
        self.decoder_stats['seeks']+=decoder.seeks
        decoder.close()

    def _capture_frame_impl(self, path: str, source_us: int, clip_id: Optional[str] = None):
        if os.path.splitext(path)[1].lower() in {'.png','.jpg','.jpeg','.webp','.bmp','.tif','.tiff'}:
            frame=self._image(path)
            if frame.ndim==2:return cv2.cvtColor(frame,cv2.COLOR_GRAY2BGR)
            return frame[...,:3]
        normalization=self.source_normalizations.get(clip_id)
        if self.decode_backend=='pts' or normalization is not None:
            from .pts_decoder import PTSDecoder
            from .source_clock import presentation_index,frame_at
            decoder_key=(path,'BT2020') if normalization is not None else path
            if decoder_key not in self.pts_decoders:
                if len(self.pts_decoders)>=2:self._close_pts(self.pts_decoders.pop(next(iter(self.pts_decoders))))
                self.pts_decoders[decoder_key]=(PTSDecoder(path,presentation_index(path),source_colorspace='BT2020') if normalization is not None else PTSDecoder(path,presentation_index(path)))
            decoder=self.pts_decoders.pop(decoder_key);self.pts_decoders[decoder_key]=decoder
            return decoder.read(frame_at(decoder.stamps,source_us))
        cap = self.captures.get(path)
        if cap is None:
            cap = cv2.VideoCapture(path)
            if not cap.isOpened():
                raise RuntimeError(f"Could not open canonical timeline media: {path}")
            self.captures[path] = cap
            fps = 30.0
            if hasattr(cap, "get"):
                try:
                    val = cap.get(cv2.CAP_PROP_FPS)
                    if val and val > 0:
                        fps = float(val)
                except Exception:
                    pass
            self.fps_map[path] = fps
            if os.path.isfile(path):
                from .source_clock import presentation_index
                stamps = presentation_index(path)
                frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                if frame_count and frame_count != len(stamps):
                    raise RuntimeError("Decoder and source timestamp frame counts differ; normalize source before export")
                self.presentation_times[path] = stamps

        fps = self.fps_map[path]
        stamps = self.presentation_times.get(path)
        if stamps:
            from .source_clock import frame_at
            target_idx = frame_at(stamps, source_us)
        else:
            target_idx = source_frame_index(source_us, fps)

        is_same_clip = (clip_id is not None and clip_id == self.last_clip_id.get(path))
        cur_idx = self.cur_frame_idx.get(path)
        next_idx = self.next_frame_idx.get(path)

        if is_same_clip:
            # 1. Exact frame match (e.g. telecine duplication / freeze)
            if cur_idx is not None and target_idx == cur_idx and path in self.last_frames:
                return self.last_frames[path]

            # 2. Contiguous sequential next frame
            if next_idx is not None and target_idx == next_idx:
                ok, frame = cap.read()
                if ok and frame is not None:
                    self.last_frames[path] = frame
                    self.cur_frame_idx[path] = target_idx
                    self.next_frame_idx[path] = target_idx + 1
                    self.last_source_us[path] = source_us
                    return frame

            # 3. Exactly 1 frame drop / skip forward
            if next_idx is not None and target_idx == next_idx + 1:
                cap.read()
                ok, frame = cap.read()
                if ok and frame is not None:
                    self.last_frames[path] = frame
                    self.cur_frame_idx[path] = target_idx
                    self.next_frame_idx[path] = target_idx + 1
                    self.last_source_us[path] = source_us
                    return frame

        # 4. Source switch, jump, backwards scrub, or real cut boundary
        cap.set(cv2.CAP_PROP_POS_FRAMES, target_idx)
        ok, frame = cap.read()
        if not ok or frame is None:
            raise RuntimeError(f"Could not decode canonical timeline media at {source_us}us: {path}")

        if stamps and abs(cap.get(cv2.CAP_PROP_POS_MSEC)/1000 - float(stamps[target_idx])) > .0006:
            # Some OpenCV builds seek VFR clips using average FPS. A deterministic
            # decode from the start is slower but cannot substitute a wrong frame.
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            for _ in range(target_idx + 1):
                ok, frame = cap.read()
                if not ok or frame is None:
                    raise RuntimeError(f"Could not decode source frame {target_idx}: {path}")

        self.cur_frame_idx[path] = target_idx
        self.next_frame_idx[path] = target_idx + 1
        self.last_frames[path] = frame
        self.last_clip_id[path] = clip_id
        self.last_source_us[path] = source_us
        return frame

    def _image(self, path: str):
        if path not in self.images:
            image = cv2.imread(path, cv2.IMREAD_UNCHANGED)
            if image is None:
                raise RuntimeError(f"Could not load composition image: {path}")
            self.images[path] = image
        return self.images[path].copy()

    @staticmethod
    def _rgba(frame: np.ndarray) -> np.ndarray:
        if frame.ndim == 2:
            return cv2.cvtColor(frame, cv2.COLOR_GRAY2RGBA)
        if frame.shape[2] == 4:
            return cv2.cvtColor(frame, cv2.COLOR_BGRA2RGBA)
        return cv2.cvtColor(frame, cv2.COLOR_BGR2RGBA)

    def _layer_source(self, layer, output_us: int, current_media_id: Optional[str],
                      current_frame: Optional[np.ndarray]):
        media_id = layer.source_media_id
        if layer.layer_type == LayerType.DERIVED_VISUAL_LAYER:
            derived = next((item for item in self.timeline.composition.derived_assets
                            if item.derived_asset_id == layer.derived_asset_id), None)
            if derived is None:
                raise RuntimeError(f"Derived composition asset is missing: {layer.derived_asset_id}")
            media_id = derived.source_media_id
        if not media_id:
            return None
        if media_id == current_media_id and current_frame is not None:
            mapping=self.timeline.map_output_to_source(output_us)
            clip=self.timeline.item(mapping["clip_id"])[1] if mapping else None
            graded=self._sequence_grade(self._normalize_source(current_frame,clip),clip,mapping['source_us'],output_us) if mapping else current_frame
            rgba = self._rgba(graded)
        else:
            asset = self.timeline.media.get(media_id)
            if asset is None:
                raise RuntimeError(f"Composition media is missing: {media_id}")
            path = self.resolve_media(asset.resolver_uri)
            extension = os.path.splitext(path)[1].lower()
            if extension in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}:
                rgba = self._rgba(self._image(path))
            else:
                local_us = max(0, output_us - layer.timeline_start_us +
                               int(layer.content.get("source_start_us", 0)))
                rgba = self._rgba(self._capture_frame(path, local_us, clip_id=layer.layer_id))
        if layer.layer_type == LayerType.DERIVED_VISUAL_LAYER:
            derived = next(item for item in self.timeline.composition.derived_assets
                           if item.derived_asset_id == layer.derived_asset_id)
            matte_path = self.resolve_media(derived.matte_reference)
            matte = self._image(matte_path)
            if matte.ndim == 3:
                matte = matte[..., 3] if matte.shape[2] == 4 else cv2.cvtColor(matte, cv2.COLOR_BGR2GRAY)
            if matte.shape != rgba.shape[:2]:
                matte = cv2.resize(matte, (rgba.shape[1], rgba.shape[0]), interpolation=cv2.INTER_LINEAR)
            rgba[..., 3] = matte
        return rgba

    def read(self, output_us: int):
        mapping = None if self.timeline.track("video").muted else self.timeline.map_output_to_source(output_us)
        active_transition=None
        if not self.timeline.track('video').muted:
            from .transitions import transition_interval
            for effect in self.timeline.composition.transitions:
                if effect.enabled:
                    start,end,left,right=transition_interval(self.timeline,effect)
                    if start<=output_us<end:
                        active_transition=(effect,start,end,left,right);break
        replaces_base=bool(active_transition and (active_transition[0].family!='occlusion_reveal' or (output_us-active_transition[1])/(active_transition[2]-active_transition[1])>=.5))
        if not mapping:
            base = np.zeros((self.height, self.width, 3), dtype=np.uint8)
            current_frame = None
            current_media_id = None
        else:
            asset = self.timeline.media[mapping["media_id"]]
            path = self.resolve_media(asset.resolver_uri)
            current_frame = self._capture_frame(path, mapping["source_us"], clip_id=mapping.get("clip_id"))
            current_media_id = mapping["media_id"]
            _, clip = self.timeline.item(mapping["clip_id"])

            framing_mode = clip.properties.get("framing_mode", "COVER") if hasattr(clip, "properties") and clip.properties else "COVER"
            active_video=[layer for layer in self.timeline.composition.layers if layer.enabled and layer.layer_type==LayerType.VIDEO_LAYER and layer.timeline_start_us<=output_us<layer.timeline_end_us]
            discarded_base=bool(active_video and self.source_occlusion is None and active_transition is None and all(layer.source_media_id==current_media_id for layer in active_video))
            base=np.zeros((self.height,self.width,3),np.uint8) if discarded_base or replaces_base else self._graded_picture(current_frame,clip,mapping['source_us'],output_us)
        if not self.timeline.track("video").muted:
            from .transitions import transition_interval
            from .composition import composite_boundary_frames
            for effect in self.timeline.composition.transitions:
                if not effect.enabled:continue
                start,end,left,right=transition_interval(self.timeline,effect)
                if start<=output_us<end:
                    progress=(output_us-start)/(end-start)
                    if effect.family=='occlusion_reveal' and progress<.5:
                        # Before the verified foreground-covered cut, ordinary
                        # canonical outgoing picture is already the exact base.
                        break
                    frames=[]
                    for item in (left,right):
                        source_us=item.source_in_us+round((output_us-item.timeline_start_us)*item.speed_num/item.speed_den)
                        path=self.resolve_media(self.timeline.media[item.media_id].resolver_uri)
                        frame=current_frame if mapping and current_frame is not None and item.media_id==current_media_id and source_us==mapping['source_us'] else self._capture_frame(path,source_us,clip_id=item.item_id)
                        frames.append(self._graded_picture(frame,item,source_us,output_us))
                    alpha=self.transition_masks.alpha(effect,output_us) if effect.family=='occlusion_reveal' else None
                    base=composite_boundary_frames(frames[0],frames[1],progress,effect,foreground_alpha=alpha)
                    break
        if self.compositor is None:
            return base
        sources = self.source_occlusion.sources(output_us,base) if self.source_occlusion else {}
        has_active_video_layer = False
        for layer in self.timeline.composition.layers:
            if not layer.enabled or not layer.timeline_start_us <= output_us < layer.timeline_end_us:
                continue
            if layer.layer_type == LayerType.VIDEO_LAYER:
                has_active_video_layer = True
            from temporal_masking.composition import is_occluder
            if is_occluder(layer):continue
            source = self._layer_source(layer, output_us, current_media_id, current_frame)
            if source is not None:
                sources[layer.derived_asset_id or layer.source_media_id or layer.layer_id] = source
        background = cv2.cvtColor(base, cv2.COLOR_BGR2RGBA) if not has_active_video_layer else None
        composed = self.compositor.render(self.timeline.composition, output_us, sources, background=background)
        return cv2.cvtColor(composed, cv2.COLOR_RGBA2BGR)

    def release(self):
        for decoder in self.pts_decoders.values():self._close_pts(decoder)
        self.pts_decoders.clear()
        for cap in self.captures.values():
            cap.release()
        self.captures.clear()
        self.fps_map.clear()
        self.presentation_times.clear()
        self.cur_frame_idx.clear()
        self.next_frame_idx.clear()
        self.last_clip_id.clear()
        self.last_source_us.clear()
        self.last_frames.clear()
        self.images.clear()
        self.grade_cache.clear()


def build_voice_timeline_command(timeline, output_path, resolve_media, role="voice"):
    """Compatibility entry point to the single canonical audio graph."""
    from .audio_rendering import build_audio_command
    command = build_audio_command(timeline, output_path, resolve_media, role)
    if command:
        command[command.index("-c:a")+1] = "pcm_s16le"
    return command


def render_voice_timeline(timeline, temp_dir, resolve_media):
    from .audio_rendering import render_audio
    return render_audio(timeline, temp_dir, resolve_media, "voice")


def render_canonical_audio(timeline, temp_dir, resolve_media):
    from .audio_rendering import render_audio
    return render_audio(timeline, temp_dir, resolve_media)
