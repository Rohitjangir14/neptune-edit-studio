(function () {
  'use strict';

  function mediaUrl(uri) {
    const normalized = String(uri || '').replace(/\\/g, '/').replace(/^\.\//, '');
    if (/^(https?:|blob:|data:)/.test(normalized)) return normalized;
    if (normalized.startsWith('background music/')) return `/bgm/${encodeURIComponent(normalized.slice(17)).replace(/%2F/g, '/')}`;
    if (/^(uploads|assets|input_videos|output_videos)\//.test(normalized)) return `/${normalized}`;
    return `/video/base`;
  }

  function canvasDimensions(project) {
    const output = project?.canonical_timeline?.output_settings || {};
    const video = project?.video || {};
    return { width: Number(output.width || video.width || 1080), height: Number(output.height || video.height || 1920) };
  }

  function fitStudioCanvas(video, project) {
    const frame = video?.parentElement;
    const stage = frame?.closest('.viewport-stage-section');
    if (!frame || !stage || !project) return;
    const dimensions = canvasDimensions(project);
    const wrapper = frame.parentElement;
    const padding = getComputedStyle(wrapper);
    const dock = wrapper.querySelector('.transport-dock-bar');
    const width = Math.max(1, wrapper.clientWidth - parseFloat(padding.paddingLeft || 0) - parseFloat(padding.paddingRight || 0));
    const height = Math.max(1, wrapper.clientHeight - parseFloat(padding.paddingTop || 0) - parseFloat(padding.paddingBottom || 0) - (dock?.offsetHeight || 0) - parseFloat(padding.rowGap || 0));
    const scale = Math.min(width / dimensions.width, height / dimensions.height);
    frame.style.flex = '0 0 auto';
    frame.style.aspectRatio = `${dimensions.width} / ${dimensions.height}`;
    frame.style.width = `${dimensions.width * scale}px`;
    frame.style.height = `${dimensions.height * scale}px`;
    const canvas = frame.querySelector('#overlayCanvas');
    if (canvas && (canvas.width !== dimensions.width || canvas.height !== dimensions.height)) {
      canvas.width = dimensions.width;
      canvas.height = dimensions.height;
    }
  }

  class CanonicalTimelinePreview {
    constructor(video, rawTimeline, hasCuratedColor = false, revision = null) {
      this.video = video;
      this.projectRevision = revision;
      this.destroyed = false;
      this.timeline = rawTimeline;
      this.videoTrack = (rawTimeline.tracks || []).find(track => track.kind === 'video');
      this.clips = (this.videoTrack?.muted ? [] : this.videoTrack?.items || []).filter(clip => clip.enabled !== false).slice().sort((a, b) => a.timeline_start_us - b.timeline_start_us);
      this.media = rawTimeline.media || {};
      this.composition = rawTimeline.composition || {};
      const captionTrack = (rawTimeline.tracks || []).find(track => track.kind === 'caption');
      const heading=rawTimeline.project_settings?.heading;
      this.nativeText = (!captionTrack?.muted && (captionTrack?.items || []).some(item => item.enabled !== false)) || !!(heading?.enabled && (heading.title || heading.subtitle));
      this.nativePlayback=null;this.playbackAudio=null;
      this.monitorCaptions = true; this.monitorOverlays = true;
      this.hasAdvancedComposition = (this.composition.layers || []).length > 0 || (this.composition.transitions || []).some(t => t.enabled !== false) || hasCuratedColor ||
        this.clips.some(clip => clip.properties?.source_normalization || (clip.properties?.sequence_color?.enabled !== false && clip.properties?.sequence_color?.strength > 0) || clip.properties?.retime_group || clip.transform?.crop || clip.properties?.framing_mode === 'CONTAIN');
      this.hasAdvancedComposition ||= this.nativeText;
      this.activeClip = this.clips[0] || null;
      this.logicalGapUs = !this.activeClip || this.activeClip.timeline_start_us > 0 ? 0 : null;
      this.playing = !video.paused;
      this.gapPlaying = false;
      this.gapTimer = null;
      this.switching = false;
      this.previewImage = null;
      this.previewObjectUrl = null;
      this.previewRequest = 0;
      this.previewSeekVersion = 0;
      this.desiredPreviewUs = null;
      this.lastPreviewUs = null;
      this.onTimeUpdate = this.onTimeUpdate.bind(this);
      video.addEventListener('timeupdate', this.onTimeUpdate);
      video.addEventListener('seeked', this.onTimeUpdate);
      this.onPlay = () => { this.playing = true; this.notifyTransport(); };
      this.onPause = () => {
        if (this.destroyed || this.gapPlaying || this.switching) return;
        if (this.video.ended && this.playing) {
          this.onTimeUpdate();
          if (this.gapPlaying || this.switching || !this.video.paused) return;
        }
        this.playing = false;
        this.notifyTransport();
      };
      video.addEventListener('play', this.onPlay);
      video.addEventListener('pause', this.onPause);
      if (this.logicalGapUs !== null) this.video.style.visibility = 'hidden';
      if (this.activeClip) this.applyTransform(this.activeClip);
      if (this.hasAdvancedComposition) {
        this.installCompositionPreview();
        this.requestCompositionPreview(0);
        this.previewTimer = window.setInterval(() => {
          if (this.isPlaying() && !this.nativePlayback?.engaged) this.requestCompositionPreview(Math.round(this.outputTime() * 1e6));
        }, 120);
      }
    }

    duration() { return (this.timeline.duration_us || 0) / 1e6; }

    rendersNativeText() { if(this.nativePlayback?.engaged)return true;return this.nativeText && this.lastPreviewUs !== null && this.previewImage?.style.visibility !== 'hidden'; }

    setMonitorVisibility({captions = true, overlays = true}) {
      if (this.monitorCaptions === captions && this.monitorOverlays === overlays) return;
      this.monitorCaptions = captions; this.monitorOverlays = overlays;
      if (this.nativePlayback?.engaged){this.nativePlayback.invalidate();return;}
      if (this.nativeText) this.invalidateCompositionPreview(Math.round(this.outputTime() * 1e6));
    }

    configurePlaybackAudio(supplier){this.playbackAudio=supplier;}
    refreshPlaybackAudio(){this.nativePlayback?.audioChanged();}
    usesRenderedAudio(){return !!this.nativePlayback?.engaged;}
    isPlaying() { return this.nativePlayback?.engaged?this.nativePlayback.isPlaying():this.playing || !this.video.paused; }

    notifyTransport() {
      if (!this.destroyed) this.video.dispatchEvent(new Event('neptune-transport'));
    }

    stopGapClock() {
      if (this.gapTimer !== null) window.clearInterval(this.gapTimer);
      this.gapTimer = null;
      this.gapPlaying = false;
    }

    play() {
      if (this.hasAdvancedComposition && !this.destroyed){
        if(!this.nativePlayback){if(!window.NeptuneNativePlayback?.create)return Promise.reject(Error('Native playback is unavailable; reload Studio.'));this.nativePlayback=window.NeptuneNativePlayback.create(this);}
        return this.nativePlayback.play();
      }
      if (this.destroyed) return Promise.resolve();
      if (this.gapPlaying) return Promise.resolve();
      if (this.outputTime() >= this.duration()) this.seek(0);
      this.playing = true;
      if (this.logicalGapUs !== null) {
        this.enterGap(this.logicalGapUs, true);
        return Promise.resolve();
      }
      return this.video.play().catch(error => { this.pause(); throw error; });
    }

    pause() {
      if(this.nativePlayback?.engaged){this.nativePlayback.pause();return;}
      if (this.gapPlaying) this.logicalGapUs = Math.round(this.outputTime() * 1e6);
      this.stopGapClock();
      this.playing = false;
      this.video.pause();
      this.notifyTransport();
    }

    enterGap(outputUs, resume) {
      this.stopGapClock();
      if (this.pendingMetadataListener) this.video.removeEventListener('loadedmetadata', this.pendingMetadataListener);
      if (this.pendingErrorListener) this.video.removeEventListener('error', this.pendingErrorListener);
      this.pendingMetadataListener = this.pendingErrorListener = null;
      this.switching = false;
      this.logicalGapUs = outputUs;
      this.gapClockStart = performance.now();
      this.gapPlaying = this.playing = resume;
      this.video.style.visibility = 'hidden';
      this.video.pause();
      this.invalidateCompositionPreview(outputUs);
      if (resume) this.gapTimer = window.setInterval(() => this.advanceGap(), 30);
      this.video.dispatchEvent(new Event('seeked'));
      this.notifyTransport();
    }

    advanceGap() {
      if (this.destroyed || !this.gapPlaying) return;
      const outputUs = Math.round(this.outputTime() * 1e6);
      if (outputUs >= this.timeline.duration_us) {
        this.pause();
      } else {
        const clip = this.clipAt(outputUs);
        if (clip) {
          this.stopGapClock();
          this.logicalGapUs = null;
          this.video.style.visibility = '';
          this.activate(clip, clip.source_in_us + (outputUs - clip.timeline_start_us) * (clip.speed_num || 1) / (clip.speed_den || 1), true);
          this.invalidateCompositionPreview(outputUs);
          this.notifyTransport();
        } else if (this.hasAdvancedComposition) this.requestCompositionPreview(outputUs);
      }
      this.video.dispatchEvent(new Event('timeupdate'));
    }

    outputTime() {return this.nativePlayback?.engaged?this.nativePlayback.outputTime():this.sourceOutputTime();}
    sourceOutputTime() {
      if (this.logicalGapUs !== null) return Math.min(this.timeline.duration_us,
        this.logicalGapUs + (this.gapPlaying ? (performance.now() - this.gapClockStart) * 1000 : 0)) / 1e6;
      const clip = this.activeClip;
      if (!clip) return 0;
      const sourceUs = this.video.currentTime * 1e6;
      return Math.max(clip.timeline_start_us, Math.min(clip.timeline_end_us,
        clip.timeline_start_us + (sourceUs - clip.source_in_us) * (clip.speed_den || 1) / (clip.speed_num || 1))) / 1e6;
    }

    clipAt(outputUs) {
      return this.clips.find(clip => outputUs >= clip.timeline_start_us && outputUs < clip.timeline_end_us) || null;
    }

    seek(outputSeconds) {
      if(this.nativePlayback?.engaged){this.nativePlayback.seek(Math.max(0,Math.min(this.duration(),outputSeconds)));return;}
      const outputUs = Math.max(0, Math.min(this.timeline.duration_us, Math.round(outputSeconds * 1e6)));
      const resume = this.isPlaying();
      const clip = this.clipAt(outputUs === this.timeline.duration_us ? Math.max(0, outputUs - 1) : outputUs);
      if (!clip) {
        this.enterGap(outputUs, resume);
        return;
      }
      this.stopGapClock();
      this.logicalGapUs = null;
      this.video.style.visibility = '';
      this.activate(clip, clip.source_in_us + (outputUs - clip.timeline_start_us) * (clip.speed_num || 1) / (clip.speed_den || 1), resume);
      this.invalidateCompositionPreview(outputUs);
    }

    activate(clip, sourceUs, wasPlaying = this.isPlaying()) {
      const asset = this.media[clip.media_id];
      const currentUrl = new URL(this.video.currentSrc || this.video.src || '/video/base', location.href).pathname;
      const nextUrl = mediaUrl(asset?.resolver_uri);
      const targetUrl = new URL(nextUrl, location.href).pathname;
      this.playing = wasPlaying;
      this.activeClip = clip;
      this.video.playbackRate = (clip.speed_num || 1) / (clip.speed_den || 1);
      this.applyTransform(clip);
      if (currentUrl !== targetUrl || this.switching) {
        if (this.pendingMetadataListener) this.video.removeEventListener('loadedmetadata', this.pendingMetadataListener);
        if (this.pendingErrorListener) this.video.removeEventListener('error', this.pendingErrorListener);
        this.switching = true;
        this.video.src = nextUrl;
        this.pendingMetadataListener = () => {
          if (this.destroyed || this.activeClip !== clip) return;
          this.video.currentTime = sourceUs / 1e6;
          this.switching = false;
          if (this.playing) this.video.play().catch(() => this.pause());
        };
        this.video.addEventListener('loadedmetadata', this.pendingMetadataListener, { once: true });
        this.pendingErrorListener = () => {
          if (this.destroyed) return;
          this.switching = false;
          this.pause();
        };
        this.video.addEventListener('error', this.pendingErrorListener, { once: true });
        this.video.load();
      } else {
        this.video.currentTime = sourceUs / 1e6;
        if (wasPlaying) this.video.play().catch(() => this.pause());
      }
    }

    onTimeUpdate() {
      if(this.nativePlayback?.engaged)return;
      if (this.destroyed || this.logicalGapUs !== null || this.switching || !this.activeClip) return;
      if (this.hasAdvancedComposition) this.requestCompositionPreview(Math.round(this.outputTime() * 1e6));
      const sourceUs = Math.round(this.video.currentTime * 1e6);
      if (sourceUs + 2000 < this.activeClip.source_out_us) return;
      const index = this.clips.findIndex(clip => clip.item_id === this.activeClip.item_id);
      const next = this.clips[index + 1];
      if ((!next && this.activeClip.timeline_end_us < this.timeline.duration_us) || (next && next.timeline_start_us > this.activeClip.timeline_end_us)) {
        this.enterGap(this.activeClip.timeline_end_us, this.isPlaying());
        return;
      }
      if (!next) { this.pause(); return; }
      this.activate(next, next.source_in_us);
    }

    applyTransform(clip) {
      if (this.hasAdvancedComposition) {
        this.video.style.transform = '';
        return;
      }
      const transform = clip.transform || {};
      const scale = Number(transform.scale || 1);
      const crop = transform.crop || {};
      const left = Number(crop.left || 0), right = Number(crop.right || 0);
      const top = Number(crop.top || 0), bottom = Number(crop.bottom || 0);
      const framingMode = (clip.properties && clip.properties.framing_mode) || 'COVER';

      if (framingMode === 'CONTAIN') {
        this.video.style.objectFit = 'contain';
        this.video.style.objectPosition = 'center center';
        const x = Number(transform.x || 0) * 50;
        const y = Number(transform.y || 0) * 50;
        this.video.style.transformOrigin = 'center center';
        this.video.style.transform = `translate(${x}%, ${y}%) scale(${scale})`;
        return;
      }

      this.video.style.objectFit = 'cover';
      const visibleW = Math.max(0.01, 1 - left - right);
      const visibleH = Math.max(0.01, 1 - top - bottom);
      const centerX = (left + visibleW / 2) * 100;
      const centerY = (top + visibleH / 2) * 100;

      this.video.style.objectPosition = `${centerX}% ${centerY}%`;
      const x = Number(transform.x || 0) * 50;
      const y = Number(transform.y || 0) * 50;
      this.video.style.transformOrigin = 'center center';
      this.video.style.transform = `translate(${x}%, ${y}%) scale(${scale})`;
    }

    installCompositionPreview() {
      const image = document.createElement('img');
      image.className = 'advanced-composition-preview';
      image.alt = '';
      image.setAttribute('aria-hidden', 'true');
      Object.assign(image.style, {
        position: 'absolute', inset: '0', width: '100%', height: '100%',
        objectFit: 'contain', pointerEvents: 'none', zIndex: '0'
      });
      this.video.insertAdjacentElement('afterend', image);
      this.previewImage = image;
    }

    invalidateCompositionPreview(outputUs) {
      this.previewSeekVersion++;
      if (this.previewImage) {
        this.previewImage.style.visibility = 'hidden';
        this.video.style.opacity = '';
        this.requestCompositionPreview(outputUs, true);
      }
    }

    async requestCompositionPreview(outputUs, force = false) {
      if (this.destroyed || !this.previewImage || this.nativePlayback?.engaged) return;
      outputUs = Math.max(0, Math.min(this.timeline.duration_us, Math.round(outputUs)));
      this.desiredPreviewUs = outputUs;
      if (this.previewBusy) return;
      if (!force && this.lastPreviewUs !== null && Math.abs(outputUs - this.lastPreviewUs) < 60_000) return;
      this.previewRequest++;
      const seekVersion = this.previewSeekVersion;
      const current = () => !this.destroyed && !this.nativePlayback?.engaged && seekVersion === this.previewSeekVersion &&
        (this.isPlaying() || outputUs === this.desiredPreviewUs);
      this.previewBusy = true;
      try {
        const textOptions = this.nativeText ? `&include_captions=true&captions_visible=${this.monitorCaptions}&overlays_visible=${this.monitorOverlays}` : '';
        const response = await fetch(`/api/composition/preview-frame?time_us=${Math.max(0, outputUs)}${this.projectRevision ? `&revision=${this.projectRevision}` : ""}${textOptions}`, { cache: 'no-store' });
        if (!response.ok) throw new Error('Preview unavailable');
        const blob = await response.blob();
        if (!current()) return;
        const url = URL.createObjectURL(blob);
        const old = this.previewObjectUrl;
        this.previewObjectUrl = url;
        this.previewImage.style.visibility = 'hidden';
        this.previewImage.onload = () => {
          if (!current() || this.previewObjectUrl !== url) return;
          this.lastPreviewUs = outputUs;
          this.previewImage.alt = '';
          this.previewImage.style.visibility = '';
          this.video.style.opacity = '0';
          this.video.dispatchEvent(new Event('neptune-picture-preview'));
        };
        this.previewImage.onerror = () => {
          if (!current() || this.previewObjectUrl !== url) return;
          this.pause();
          this.previewImage.alt = 'Graded preview unavailable. Check the color preset or reload.';
        };
        this.previewImage.src = url;
        if (old) URL.revokeObjectURL(old);
      } catch (_) {
        if (!current()) return;
        this.pause();
        this.previewImage.alt = 'Graded preview unavailable. Check the color preset or reload.';
      } finally {
        this.previewBusy = false;
        if (!this.destroyed && (seekVersion !== this.previewSeekVersion || outputUs !== this.desiredPreviewUs)) {
          this.requestCompositionPreview(this.desiredPreviewUs, true);
        }
      }
    }

    destroy() {
      this.destroyed = true;this.nativePlayback?.destroy();
      if (this.gapPlaying) this.logicalGapUs = Math.round(this.outputTime() * 1e6);
      this.stopGapClock();
      this.playing = false;
      this.previewRequest++;
      this.video.playbackRate = 1;
      this.video.removeEventListener('timeupdate', this.onTimeUpdate);
      this.video.removeEventListener('seeked', this.onTimeUpdate);
      this.video.removeEventListener('play', this.onPlay);
      this.video.removeEventListener('pause', this.onPause);
      if (this.pendingMetadataListener) this.video.removeEventListener('loadedmetadata', this.pendingMetadataListener);
      if (this.pendingErrorListener) this.video.removeEventListener('error', this.pendingErrorListener);
      this.video.style.transform = '';
      this.video.style.opacity = '';
      this.video.style.visibility = '';
      if (this.previewTimer) window.clearInterval(this.previewTimer);
      if (this.previewObjectUrl) URL.revokeObjectURL(this.previewObjectUrl);
      if (this.previewImage) {
        this.previewImage.onload = this.previewImage.onerror = null;
        this.previewImage.remove();
      }
    }
  }

  window.NeptuneTimelinePreview = {
    mediaUrl,
    canvasDimensions,
    fitStudioCanvas,
    create(video, project) {
      if (!video || !project) return null;
      const color = Boolean(project.color_grading?.enabled && project.color_grading?.curated);
      let timeline = project.canonical_timeline;
      if (!timeline && color) {
        const end = Math.round((project.video?.duration || video.duration || 0) * 1e6);
        timeline = { duration_us: end, media: { base: { resolver_uri: project.video?.source_file } },
          tracks: [{ kind: 'video', items: [{ item_id: 'base', media_id: 'base', source_in_us: 0,
            source_out_us: end, timeline_start_us: 0, timeline_end_us: end }] }] };
      }
      if (!timeline) return null;
      return new CanonicalTimelinePreview(video, timeline, color, project.revision);
    }
  };
})();
