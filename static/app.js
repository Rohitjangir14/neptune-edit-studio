document.addEventListener('DOMContentLoaded', () => {
  // Global Project State
  let projectState = null;
  // Keep the saved coarse mirror separate from optimistic, debounced inputs.
  let legacyAudioInspectorProject = null;
  let legacyAudioInspectorAudio = null;
  // Mutations carry the revision of the visible project snapshot.
  function revisionFetch(url, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.method && options.method.toUpperCase() !== 'GET' && projectState?.revision && !headers.has('X-Neptune-Revision')) {
      headers.set('X-Neptune-Revision', String(projectState.revision));
    }
    return window.fetch(url, { ...options, headers });
  }
  let historyData = { current_index: 0, history: [] };
  let currentEditingOverlay = null;
  let isAddOverlayMode = false;
  let isDraggingPlayhead = false;
  let preloadedAssets = {};

  // Mouse Dragging for Canvas Subtitle
  let isHoveringSubtitle = false;
  let isDraggingSubtitle = false;
  let dragStartY = 0;
  let initialSubtitleY = 1050;
  let currentSubtitleBBox = null;

  // Utility: HTML Sanitizer
  function escapeHtml(text) {
    if (!text) return '';
    return String(text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  // DOM Elements
  const videoPlayer = document.getElementById('baseVideoPlayer');
  const overlayCanvas = document.getElementById('overlayCanvas');
  const ctx = overlayCanvas.getContext('2d');
  const bgmAudio = document.getElementById('bgmAudioPlayer');
  let timelinePreview = null;
  const canonicalVoiceAudio = new Audio();
  let audioPreviewRevision = null;
  const usesMasterAudio = () => !!projectState?.canonical_timeline && (
    !!projectState.canonical_timeline.project_settings?.audio_mix ||
    projectState.canonical_timeline.tracks.some(track => track.kind === 'audio' && track.items.some(item => item.audio)));
  // Coarse legacy controls cannot target authored source-based soundtrack data.
  // Match the backend guard; muted/disabled items still own their settings.
  function canonicalAudioRequiresSoundtrack(timeline, legacyAudio = null) {
    if (!timeline) return false;
    if (timeline.project_settings?.audio_mix != null) return true;
    const tracks = timeline.tracks || [];
    if (tracks.some(track => (track.items || []).some(item => item.audio != null))) return true;
    const audioTracks = tracks.filter(track => track.kind === 'audio');
    if (audioTracks.length > 1) return true;
    const legacyProperties = ['role', 'gain', 'loop', 'fade_in_us', 'fade_out_us'];
    const legacyIds = { voice: 'audio_voice_main', bgm: 'audio_bgm_main' };
    return audioTracks.some(track => track.muted || (track.items || []).some(item => {
      const role = item.properties?.role;
      const requiredProperties = role === 'bgm' ? legacyProperties : ['role', 'gain'];
      const origin = item.provenance || {};
      const transform = item.transform || {};
      const authored = origin.origin !== 'legacy_adapter' ||
        origin.reason !== 'Projected from the pre-timeline project schema' ||
        origin.confidence != null || (origin.evidence || []).length > 0 || (origin.priority ?? 100) !== 100 ||
        item.item_id !== legacyIds[role] ||
        timeline.media?.[item.media_id]?.audio_rights != null ||
        item.enabled === false || Object.keys(item.metadata || {}).length > 0 ||
        (transform.scale ?? 1) !== 1 || (transform.x ?? 0) !== 0 || (transform.y ?? 0) !== 0 ||
        transform.crop != null || (transform.interpolation ?? 'hold') !== 'hold' ||
        !!item.text || Object.keys(item.style || {}).length > 0 || (item.words || []).length > 0 || !!item.style_template_id ||
        Object.keys(item.properties || {}).some(key => !legacyProperties.includes(key)) ||
        requiredProperties.some(key => !Object.prototype.hasOwnProperty.call(item.properties || {}, key)) ||
        (item.speed_num ?? 1) !== 1 || (item.speed_den ?? 1) !== 1 ||
        item.timeline_start_us !== 0 || item.timeline_end_us !== timeline.duration_us ||
        (role === 'voice' && item.source_in_us !== 0);
      if (authored || legacyAudio === null) return authored;
      const properties = item.properties || {};
      const number = (record, key, fallback) => {
        if (record[key] === undefined) return fallback;
        if (record[key] === null || String(record[key]).trim() === '') return NaN;
        return Number(record[key]);
      };
      if (role === 'voice') return number(properties, 'gain', 1) !== number(legacyAudio, 'voice_volume', 1);
      const asset = timeline.media?.[item.media_id];
      return !asset || asset.resolver_uri !== String(legacyAudio.bgm_file || '').replace(/\\/g, '/') ||
        number(properties, 'gain', 0) !== number(legacyAudio, 'bgm_volume', 0) ||
        Boolean(properties.loop === undefined ? true : properties.loop) !== Boolean(legacyAudio.bgm_loop === undefined ? true : legacyAudio.bgm_loop) ||
        item.source_in_us !== Math.round(number(legacyAudio, 'bgm_start_offset', 0) * 1e6) ||
        number(properties, 'fade_in_us', 0) !== Math.round(number(legacyAudio, 'fade_in', 0) * 1e6) ||
        number(properties, 'fade_out_us', 0) !== Math.round(number(legacyAudio, 'fade_out', 0) * 1e6);
    }));
  }
  const legacyAudioControlsProtected = () => canonicalAudioRequiresSoundtrack(projectState?.canonical_timeline, legacyAudioInspectorProject === projectState ? legacyAudioInspectorAudio : (projectState?.audio || {}));
  function refreshLegacyAudioInspector() {
    if (legacyAudioInspectorProject !== projectState) {
      legacyAudioInspectorProject = projectState;
      legacyAudioInspectorAudio = { ...(projectState?.audio || {}) };
    }
    const protectedAudio = legacyAudioControlsProtected();
    const guidance = 'Edit authored levels and automation in Soundtrack.';
    for (const id of ['btnMuteA1', 'btnSoloA1', 'btnMuteA2', 'btnSoloA2', 'voiceVolSlider', 'bgmVolSlider', 'bgmFadeInInput', 'bgmFadeOutInput']) {
      const control = document.getElementById(id);
      if (!control) continue;
      control.disabled = protectedAudio;
      control.title = protectedAudio ? guidance : '';
      if (protectedAudio) control.setAttribute('aria-describedby', 'legacyAudioControlsNotice');
      else control.removeAttribute('aria-describedby');
    }
    const notice = document.getElementById('legacyAudioControlsNotice');
    if (notice) notice.hidden = !protectedAudio;
    const audio = projectState?.audio || {};
    for (const [slider, metric, key, fallback] of [
      [voiceVolSlider, voiceVolValue, 'voice_volume', 1.0],
      [bgmVolSlider, bgmVolValue, 'bgm_volume', 0.45]
    ]) {
      if (slider) {
        slider.hidden = protectedAudio;
        if (!protectedAudio) slider.value = (audio[key] ?? fallback) * 100;
      }
      if (metric) metric.textContent = protectedAudio ? 'Soundtrack' : `${Math.round((audio[key] ?? fallback) * 100)}%`;
    }
    for (const [input, key, fallback] of [
      [bgmFadeInInput, 'fade_in', 0.5], [bgmFadeOutInput, 'fade_out', 1.8]
    ]) {
      if (!input) continue;
      input.value = protectedAudio ? '' : (audio[key] ?? fallback);
      input.placeholder = protectedAudio ? 'Soundtrack' : '';
    }
    if (bgmAudio && !projectState?.canonical_timeline) bgmAudio.volume = audio.bgm_volume ?? 0.45;
  }
  function blockLegacyAudioEdit() {
    if (!legacyAudioControlsProtected()) return false;
    refreshLegacyAudioInspector();
    return true;
  }
  const voiceMonitor = () => projectState?.canonical_timeline ? canonicalVoiceAudio : videoPlayer;
  function refreshCanonicalAudio() {
    refreshLegacyAudioInspector();
    if (!projectState?.canonical_timeline) {
      canonicalVoiceAudio.pause();
      if (audioPreviewRevision !== null) {
        videoPlayer.muted = false;
        if (bgmAudio) { bgmAudio.src = projectState?.audio?.bgm_file ? window.NeptuneTimelinePreview.mediaUrl(projectState.audio.bgm_file) : ''; bgmAudio.loop = !!projectState?.audio?.bgm_loop; }
      }
      audioPreviewRevision = null;
      return;
    }
    videoPlayer.muted = true;
    if (audioPreviewRevision === projectState.revision) return;
    audioPreviewRevision = projectState.revision;
    canonicalVoiceAudio.pause();
    canonicalVoiceAudio.src = `/api/timeline/audio?revision=${audioPreviewRevision}&role=${usesMasterAudio() ? 'mix' : 'voice'}`;
    canonicalVoiceAudio.volume = 1;
    if (bgmAudio) {
      bgmAudio.pause();
      if (usesMasterAudio()) { bgmAudio.removeAttribute('src'); bgmAudio.load(); }
      else bgmAudio.src = `/api/timeline/audio?revision=${audioPreviewRevision}&role=bgm`;
      bgmAudio.volume = 1; bgmAudio.loop = false;
    }
  }
  canonicalVoiceAudio.addEventListener('error', () => {
    if (projectState?.canonical_timeline && !timelinePreview?.usesRenderedAudio?.()) { pauseTimeline(); showToast('Canonical audio preview failed; reload the project', '🔇'); }
  });
  function syncCanonicalVoice(play = false) {
    if (!projectState?.canonical_timeline) return;
    if(timelinePreview?.usesRenderedAudio?.()){canonicalVoiceAudio.pause();bgmAudio?.pause();return;}
    videoPlayer.muted = true;
    canonicalVoiceAudio.currentTime = getTimelineTime();
    if (play) canonicalVoiceAudio.play().catch(error => { pauseTimeline(); showToast(error.message, '🔇'); });
  }
  function syncTransportAudio() {
    if(timelinePreview?.usesRenderedAudio?.()){canonicalVoiceAudio.pause();bgmAudio?.pause();return;}
    if (!isTimelinePlaying()) {
      canonicalVoiceAudio.pause();
      if (projectState?.canonical_timeline && bgmAudio) bgmAudio.pause();
      return;
    }
    syncCanonicalVoice(true);
    if (projectState?.canonical_timeline && bgmAudio && !usesMasterAudio() && !timelinePreview?.usesRenderedAudio?.()) {
      bgmAudio.currentTime = getTimelineTime();
      bgmAudio.play().catch(error => { pauseTimeline(); showToast(error.message, '🔇'); });
    }
  }
  videoPlayer.addEventListener('play', syncTransportAudio);
  videoPlayer.addEventListener('neptune-transport', () => { syncTransportAudio(); markCanvasDirty(); });
  videoPlayer.addEventListener('neptune-picture-preview', () => markCanvasDirty());
  videoPlayer.addEventListener('pause', () => { if (!isTimelinePlaying()) syncTransportAudio(); });
  videoPlayer.addEventListener('seeked', () => syncCanonicalVoice(isTimelinePlaying()));
  videoPlayer.addEventListener('timeupdate', () => {
    if (projectState?.canonical_timeline && Math.abs(canonicalVoiceAudio.currentTime - getTimelineTime()) > .15) syncCanonicalVoice(isTimelinePlaying());
  });
  const isTimelinePlaying = () => timelinePreview ? timelinePreview.isPlaying() : !videoPlayer.paused;
  const playTimeline = () => timelinePreview ? timelinePreview.play() : videoPlayer.play();
  const pauseTimeline = () => timelinePreview ? timelinePreview.pause() : videoPlayer.pause();
  const getTimelineTime = () => timelinePreview ? timelinePreview.outputTime() : videoPlayer.currentTime;
  const getTimelineDuration = () => timelinePreview ? timelinePreview.duration() : (projectState?.video?.duration || videoPlayer.duration || 0);
  const seekTimelineTime = (seconds) => timelinePreview ? timelinePreview.seek(seconds) : (videoPlayer.currentTime = seconds);
  const studioStage = videoPlayer.closest('.viewport-stage-section');
  if (studioStage && window.ResizeObserver) {
    new ResizeObserver(() => {
      window.NeptuneTimelinePreview?.fitStudioCanvas(videoPlayer, projectState);
      markCanvasDirty();
    }).observe(studioStage.querySelector('.viewport-canvas-wrapper') || studioStage);
  }

  // Controls & Displays
  const btnToStart = document.getElementById('btnToStart');
  const btnStepBack = document.getElementById('btnStepBack');
  const btnPlayPause = document.getElementById('btnPlayPause');
  const playPauseIcon = document.getElementById('playPauseIcon');
  const btnStepForward = document.getElementById('btnStepForward');
  const btnToEnd = document.getElementById('btnToEnd');
  const btnLoop = document.getElementById('btnLoop');
  const currentTimeDisplay = document.getElementById('currentTimeDisplay');
  const durationDisplay = document.getElementById('durationDisplay');
  const btnMuteToggle = document.getElementById('btnMuteToggle');
  const btnToggleSafeArea = document.getElementById('btnToggleSafeArea');
  const safeAreaGuide = document.getElementById('safeAreaGuide');
  const currentTimeCueBadge = document.getElementById('currentTimeCueBadge');

  // Workspace Switcher & Pipeline Steps
  const workspaceModeBtns = document.querySelectorAll('.workspace-mode-btn');
  const stepButtons = document.querySelectorAll('.pipe-step');
  const workflowStepViews = document.querySelectorAll('.step-view');
  const btnNextSteps = document.querySelectorAll('.btn-next-step');
  const btnPrevSteps = document.querySelectorAll('.btn-prev-step');

  // Step 1: Transcription Elements
  const sourceVideoName = document.getElementById('sourceVideoName');
  const whisperModelSelect = document.getElementById('whisperModelSelect');
  const whisperLangSelect = document.getElementById('whisperLangSelect');
  const btnRunTranscription = document.getElementById('btnRunTranscription');
  const transcribeProgressBox = document.getElementById('transcribeProgressBox');
  const transcribeProgressPct = document.getElementById('transcribeProgressPct');
  const transcribeProgressBar = document.getElementById('transcribeProgressBar');
  const transcribeStatusMsg = document.getElementById('transcribeStatusMsg');
  const phraseCountBadge = document.getElementById('phraseCountBadge');
  const transcriptList = document.getElementById('transcriptList');
  const btnAddPhrase = document.getElementById('btnAddPhrase');

  // Step 2: Templates & Inspector Elements
  const templateCards = document.querySelectorAll('.template-item');
  const fontButtons = document.querySelectorAll('.font-btn');
  const btnToggleBold = document.getElementById('btnToggleBold');
  const btnToggleItalic = document.getElementById('btnToggleItalic');
  const btnToggleUnderline = document.getElementById('btnToggleUnderline');
  const alignButtons = document.querySelectorAll('.align-btn');
  const fontSizeSlider = document.getElementById('fontSizeSlider');
  const fontSizeValue = document.getElementById('fontSizeValue');
  const textColorPicker = document.getElementById('textColorPicker');
  const colorPresets = document.querySelectorAll('.color-preset');
  const positionYSlider = document.getElementById('positionYSlider');
  const positionYValue = document.getElementById('positionYValue');
  const posButtons = document.querySelectorAll('.pos-btn');

  // Step 3: Visual Overlays Elements
  const overlaysList = document.getElementById('overlaysList');
  const overlayCountText = document.getElementById('overlayCountText');
  const btnOpenVisualAdder = document.getElementById('btnOpenVisualAdder');

  // Step 4: Audio & Export Elements
  const voiceVolSlider = document.getElementById('voiceVolSlider');
  const voiceVolValue = document.getElementById('voiceVolValue');
  const bgmVolSlider = document.getElementById('bgmVolSlider');
  const bgmVolValue = document.getElementById('bgmVolValue');
  const bgmFadeInInput = document.getElementById('bgmFadeInInput');
  const bgmFadeOutInput = document.getElementById('bgmFadeOutInput');
  const headingToggle = document.getElementById('headingToggle');
  const headingTitleInput = document.getElementById('headingTitleInput');
  const headingSubtitleInput = document.getElementById('headingSubtitleInput');
  const btnExportVideo = document.getElementById('btnExportVideo');
  const btnHeaderExport = document.getElementById('btnHeaderExport');

  // Timeline Elements & Controls
  const timelineTracksWrapper = document.getElementById('timelineTracksWrapper');
  const timelineRuler = document.getElementById('timelineRuler');
  const timelinePlayhead = document.getElementById('timelinePlayhead');
  const trackVisualsContent = document.getElementById('trackVisualsContent');
  const trackSubtitlesContent = document.getElementById('trackSubtitlesContent');
  const btnZoomIn = document.getElementById('btnZoomIn');
  const btnZoomOut = document.getElementById('btnZoomOut');
  const zoomLevelText = document.getElementById('zoomLevelText');
  const timelineZoomSlider = document.getElementById('timelineZoomSlider');
  const btnFitTimeline = document.getElementById('btnFitTimeline');
  const btnSnapToggle = document.getElementById('btnSnapToggle');
  const btnRazorSplit = document.getElementById('btnRazorSplit');
  const btnRippleDelete = document.getElementById('btnRippleDelete');
  const timelinePlayheadTimecode = document.getElementById('timelinePlayheadTimecode');
  const timelineTotalTimecode = document.getElementById('timelineTotalTimecode');

  // Track Header Actions
  const btnToggleVisV2 = document.getElementById('btnToggleVisV2');
  const btnLockV2 = document.getElementById('btnLockV2');
  const btnToggleVisV1 = document.getElementById('btnToggleVisV1');
  const btnLockV1 = document.getElementById('btnLockV1');
  const btnMuteA1 = document.getElementById('btnMuteA1');
  const btnSoloA1 = document.getElementById('btnSoloA1');
  const btnLockA1 = document.getElementById('btnLockA1');
  const btnMuteA2 = document.getElementById('btnMuteA2');
  const btnSoloA2 = document.getElementById('btnSoloA2');
  const btnLockA2 = document.getElementById('btnLockA2');

  // Track Operational Flags
  let trackVisV2 = true;
  let trackVisV1 = true;
  let trackLockV2 = false;
  let trackLockV1 = false;
  let trackLockA1 = false;
  let trackLockA2 = false;
  let isSnappingEnabled = true;
  let timelineZoom = 1.0;
  let activeEditingTool = 'select';
  let selectedTimelineItemId = null;
  let canonicalEditPending = false;
  let canonicalEditOperation = null;
  const initialObjectContext = window.NeptuneEditorContext?.parse(window.location.search);
  let selectedCanonicalObject = initialObjectContext?.requested ? {kind:initialObjectContext.kind,id:initialObjectContext.id,track_id:initialObjectContext.track_id} : null;
  let selectionFromContext = !!initialObjectContext?.requested;
  let initialObjectTimeApplied = false;

  function canonicalSelectionStatus() {
    return selectionFromContext ? window.NeptuneEditorContext.resolve(projectState,initialObjectContext) : {allowed:true};
  }

  function canonicalInitialOutputTime(fallback) {
    if(selectionFromContext && !initialObjectTimeApplied && canonicalSelectionStatus().allowed &&
        window.NeptuneCanonicalView.find(projectState,selectedCanonicalObject) && Number.isSafeInteger(initialObjectContext.output_us)){
      initialObjectTimeApplied=true;
      return Math.min(projectState.canonical_timeline.duration_us,initialObjectContext.output_us)/1e6;
    }
    return fallback;
  }

  function renderCanonicalProject() {
    const view = window.NeptuneCanonicalView;
    if (!view) return;
    const canonical = projectState?.canonical_timeline;
    const headers = document.getElementById('canonicalTrackHeaders');
    const lanes = document.getElementById('canonicalTimelineLanes');
    headers.hidden = lanes.hidden = !canonical;
    document.querySelector('.nle-timeline-panel').classList.toggle('canonical-project-timeline',!!canonical);
    document.querySelectorAll('#timelineTrackHeaders > .track-control-header, #laneSubtitles, #laneVisuals, #laneSpeech, #laneAudio').forEach(node=>node.hidden=!!canonical);
    const inspector=document.getElementById('canonicalObjectInspector');
    inspector.hidden = !canonical || !selectedCanonicalObject;
    if (!canonical) return;
    const duration=Math.max(1,Math.round((getTimelineDuration() || 0)*1e6));
    view.render({state:projectState,selection:selectedCanonicalObject,duration,headers,lanes,
      select:(ref,start)=>{
        selectionFromContext=false;selectedCanonicalObject={...ref};
        const row=view.find(projectState,ref);
        selectedTimelineItemId=row?.type==='video'?ref.id:null;
        pauseTimeline();seekTimelineTime(start/1e6);renderCanonicalProject();markCanvasDirty();
        if(row?.type==='video' && activeEditingTool==='razor')splitSelectedVideo();
      }});
    const status=canonicalSelectionStatus();
    view.inspector({state:projectState,selection:selectedCanonicalObject,root:inspector,
      pending:canonicalEditPending || !status.allowed,edit:editCanonicalObject,open:openCanonicalEditor});
    if(!status.allowed){const note=document.createElement('p');note.textContent=status.reason+' Select the current object in the timeline to continue.';inspector.prepend(note);}
    const row=view.find(projectState,selectedCanonicalObject);
    selectedTimelineItemId=row?.type==='video' && status.allowed?row.ref.id:null;
    const nonvideo=!!selectedCanonicalObject && row?.type!=='video';
    if(btnRazorSplit)btnRazorSplit.disabled=nonvideo || canonicalEditPending || !!row?.locked;
    if(btnRippleDelete)btnRippleDelete.disabled=nonvideo || canonicalEditPending || !!row?.locked;
  }

  async function openCanonicalEditor(ref,path) {
    try {
      if(!canonicalSelectionStatus().allowed)throw Error('Select this object again from the current timeline before opening an editor.');
      await flushPendingSave();
      if(isDirty || saveBlockedReason)throw Error('Resolve unsaved project changes before opening an editor.');
      if(!window.NeptuneCanonicalView.find(projectState,ref))throw Error('The selected object no longer exists.');
      window.location.assign(window.NeptuneEditorContext.href(projectState,ref,Math.round(getTimelineTime()*1e6),path));
    } catch(error){showToast(error.message,'⚠️',5000);}
  }

  function editCanonicalObject(ref,property,value) {
    if(canonicalEditOperation)return canonicalEditOperation;
    if(canonicalEditPending || historyNavigationPromise)return Promise.resolve({success:false});
    canonicalEditPending=true;renderCanonicalProject();
    canonicalEditOperation=(async()=>{
      try {
        await flushPendingSave();
        if(!canonicalSelectionStatus().allowed)throw saveError('Select this object again from the current timeline.');
        const row=window.NeptuneCanonicalView.find(projectState,ref);
        if(!row)throw saveError('Selected object no longer exists.');
        if(row.locked)throw saveError('Selected object or track is locked.');
        let action;
        if(row.ref.kind==='layer' && property==='enabled')action={action_type:'UPDATE_COMPOSITION_LAYER',target_ids:[ref.id],parameters:{changes:{enabled:value}}};
        else if(row.type==='audio' && row.track?.kind==='audio' && property==='enabled' && typeof value==='boolean')action={action_type:'UPDATE_AUDIO_ITEM',target_ids:[ref.id],parameters:{enabled:value}};
        else if(row.type==='audio' && row.track?.kind==='audio' && row.node.audio && property==='gain' && Number.isFinite(value) && value>=-96 && value<=24)action={action_type:'UPDATE_AUDIO_ITEM',target_ids:[ref.id],parameters:{audio:{gain_db:value}}};
        else if(row.type==='caption' && row.track?.kind==='caption' && property==='captionWords' &&
            projectState.canonical_timeline.tracks?.find(track=>track.kind==='caption')?.track_id===row.ref.track_id &&
            Array.isArray(value) && value.length>0 && value.length===row.node.words?.length &&
            value.every((word,index)=>typeof word==='string' && word.trim() && (word===row.node.words[index].word || word.trim().split(/\s+/u).length===1))){
          action={action_type:'UPDATE_CAPTION_TEXT',target_ids:[ref.id],parameters:{words:value.map((word,index)=>word===row.node.words[index].word?word:word.trim())}};
        }
        else throw saveError('This editing operation is not supported for the selected object.');
        const generation=localEditGeneration;
        const attempt={kind:'canonical',operationId:operationId(),expectedRevision:projectState.revision,generation};
        updateSaveIndicator('saving','Saving object…');
        const result=await requestCommittedMutation('/api/edit-plan/apply',{
          expected_revision:attempt.expectedRevision,origin:'user',summary:property==='captionWords'?'Correct selected caption words':'Edit selected canonical object',
          actions:[{...action,origin:'user',reason:property==='captionWords'?'Manual timed-word correction':'Manual selected-object edit'}]},attempt);
        if(generation!==localEditGeneration)throw saveError('Object edit committed while local edits were made. Local edits are kept; refresh or resolve the conflict.','conflict');
        acceptCommittedState(result.state,generation);saveBlockedReason=null;updateSaveIndicator('saved','Saved');
        return result;
      } catch(error){
        queuedSave=null;const failure=reportSaveFailure(error);settleSaveWaiters(failure);showToast(error.message,'⚠️',5000);return failure;
      } finally {
        await fetchHistory();canonicalEditPending=false;canonicalEditOperation=null;renderCanonicalProject();
      }
    })();
    return canonicalEditOperation;
  }

  document.getElementById('timelineScrollContainer').addEventListener('scroll',()=>{
    document.getElementById('canonicalTrackHeaders').scrollTop=document.getElementById('timelineScrollContainer').scrollTop;
  });
  window.addEventListener('pageshow',event=>{if(event.persisted)initProject();});

  function selectedVideoItem() {
    return (projectState?.canonical_timeline?.tracks || [])
      .filter(track => track.kind === 'video')
      .flatMap(track => track.items || [])
      .find(item => item.item_id === selectedTimelineItemId) || null;
  }

  async function applyTimelineAction(action, description) {
    if (canonicalEditPending) return;
    if (isDirty) { showToast('Save pending edits before editing a source clip', '💾'); return; }
    canonicalEditPending = true;
    try {
      const result = await revisionFetch('/api/edit-plan/apply', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ expected_revision: projectState.revision,
          origin: 'user', summary: description, actions: [{ ...action, origin: 'user', reason: description }] })
      });
      if (!result.ok) throw new Error(await result.text());
      await initProject();
      showToast(description, '🎞');
    } catch (error) { showToast(`Clip edit failed: ${error.message}`, '⚠'); }
    finally { canonicalEditPending = false; }
  }

  function splitSelectedVideo() {
    if(selectedCanonicalObject && window.NeptuneCanonicalView.find(projectState,selectedCanonicalObject)?.type!=='video')return true;
    const item = selectedVideoItem();
    if (!item) return false;
    const at = Math.round(getTimelineTime() * 1e6);
    if (at <= item.timeline_start_us || at >= item.timeline_end_us) {
      showToast('Place the playhead inside the selected source clip to split', '✂️');
      return true;
    }
    applyTimelineAction({ action_type: 'SPLIT_CLIP', target_ids: [item.item_id], time_us: at },
      `Split source clip at ${formatTime(at / 1e6)}`);
    return true;
  }

  // History Elements
  const btnUndo = document.getElementById('btnUndo');
  const btnRedo = document.getElementById('btnRedo');
  const btnToggleHistory = document.getElementById('btnToggleHistory');
  const historyBadge = document.getElementById('historyBadge');
  const historyDrawer = document.getElementById('historyDrawer');
  const btnCloseHistory = document.getElementById('btnCloseHistory');
  const historyItemsList = document.getElementById('historyItemsList');

  // Pixabay Search Modal Elements
  const searchModal = document.getElementById('searchModal');
  const modalCloseBtn = document.getElementById('modalCloseBtn');
  const modalTitle = document.getElementById('modalTitle');
  const modalTimingRow = document.getElementById('modalTimingRow');
  const modalStartSec = document.getElementById('modalStartSec');
  const modalEndSec = document.getElementById('modalEndSec');
  const modalCueName = document.getElementById('modalCueName');
  const modalSearchInput = document.getElementById('modalSearchInput');
  const modalTypeSelect = document.getElementById('modalTypeSelect');
  const modalSearchBtn = document.getElementById('modalSearchBtn');
  const searchResultsGrid = document.getElementById('searchResultsGrid');

  // Export Modal Elements
  const exportModal = document.getElementById('exportModal');
  const exportProgressPct = document.getElementById('exportProgressPct');
  const exportStatusMessage = document.getElementById('exportStatusMessage');
  const exportProgressBar = document.getElementById('exportProgressBar');
  const exportActionsRow = document.getElementById('exportActionsRow');
  const btnCloseExportModal = document.getElementById('btnCloseExportModal');

  // -------------------------------------------------------------
  // 1. Initial Load & Project Synchronization
  // -------------------------------------------------------------
  let loadedBaseSource = '';

  async function initProject(discardLocal = false) {
    const loadGeneration = localEditGeneration;
    try {
      const persistence = await readPersistenceStatus();
      if (!persistence.state || !persistence.state.revision) throw saveError('No committed project is available', persistence.status === 'recovery_required' ? 'recovery' : 'error');
      if (projectState && (loadGeneration !== localEditGeneration || (!discardLocal && isDirty))) {
        if (persistence.state.revision !== projectState.revision) {
          saveBlockedReason = 'conflict';
          updateSaveIndicator('conflict', 'Revision conflict', 'A newer project is available; local edits are kept.');
        }
        return false;
      }
      projectState = persistence.state;
      window.__projectState = projectState;
      lastSavedRevision = projectState.revision;
      savedEditGeneration = localEditGeneration;
      isDirty = false;
      unresolvedAttempt = null;
      saveBlockedReason = persistence.status === 'recovery_required' ? 'recovery' : null;
      updateSaveIndicator(saveBlockedReason || 'saved', saveBlockedReason ? 'Recovery required' : 'Saved', persistence.message || '');
      window.__seekTimelineTime = seekTimelineTime;
      window.__getTimelineTime = getTimelineTime;
      preloadVisualAssets();
      syncUIFromState();
      await fetchHistory();
      renderTimeline();
      startRealTimeRenderLoop();
      if (typeof loadBRollCatalog === 'function') loadBRollCatalog();
      return true;
    } catch (err) {
      console.error('Failed to initialize project:', err);
      saveBlockedReason = err.saveStatus || 'error';
      updateSaveIndicator(saveBlockedReason, saveBlockedReason === 'recovery' ? 'Recovery required' : 'Project load failed', err.message);
      return false;
    }
  }

  function preloadVisualAssets() {
    if (!projectState || !projectState.overlays) return;
    projectState.overlays.forEach(ov => {
      if (!ov.file) return;
      if (ov.type === 'image') {
        if (!preloadedAssets[ov.id] || !(preloadedAssets[ov.id] instanceof Image)) {
          const img = new Image();
          img.src = `/assets/${ov.file}`;
          preloadedAssets[ov.id] = img;
        }
      } else if (ov.type === 'video') {
        if (!preloadedAssets[ov.id] || !(preloadedAssets[ov.id] instanceof HTMLVideoElement)) {
          const vid = document.createElement('video');
          vid.src = `/assets/${ov.file}`;
          vid.muted = true;
          vid.playsInline = true;
          vid.preload = 'metadata';
          preloadedAssets[ov.id] = vid;
        }
      }
    });
  }

  function syncUIFromState() {
    if (!projectState) return;
    const source = projectState.video?.source_file || '';
    if (source !== loadedBaseSource) {
      loadedBaseSource = source;
      if (source) {
        videoPlayer.src = '/video/base?t=' + Date.now();
      } else {
        videoPlayer.removeAttribute('src');
      }
      videoPlayer.load();
    }
    window.NeptuneTimelinePreview?.fitStudioCanvas(videoPlayer, projectState);
    if (timelinePreview?.projectRevision !== projectState.revision) {
      const time = canonicalInitialOutputTime(timelinePreview?.outputTime() || 0);
      if (timelinePreview) timelinePreview.destroy();
      timelinePreview = window.NeptuneTimelinePreview?.create(videoPlayer, projectState) || null;
      timelinePreview?.configurePlaybackAudio?.(()=>{
        const voiceMuted=voiceMonitor().muted,bgmMuted=!!bgmAudio?.muted;
        return usesMasterAudio()?{role:'mix',muted:voiceMuted}:{role:voiceMuted&&!bgmMuted?'bgm':bgmMuted&&!voiceMuted?'voice':'mix',muted:voiceMuted&&bgmMuted};
      });
      timelinePreview?.setMonitorVisibility?.({captions: trackVisV2, overlays: trackVisV1});
      if (timelinePreview) {
        timelinePreview.projectRevision = projectState.revision;
        timelinePreview.seek(Math.min(time, timelinePreview.duration()));
      }
      window.__timelinePreview = timelinePreview;
    }
    const tracks = projectState.canonical_timeline?.tracks || [];
    trackLockV1 = !!tracks.find(t => t.kind === 'video')?.locked;
    trackLockV2 = !!tracks.find(t => t.kind === 'overlay')?.locked;
    trackLockA1 = trackLockA2 = !!tracks.find(t => t.kind === 'audio')?.locked;
    [[btnLockV1, trackLockV1], [btnLockV2, trackLockV2], [btnLockA1, trackLockA1], [btnLockA2, trackLockA2]].forEach(([button, locked]) => button?.classList.toggle('active', locked));
    markCanvasDirty();

    const transcriptionTarget=window.NeptuneCanonicalView?.transcriptionTarget?.(projectState);
    if(sourceVideoName && transcriptionTarget)sourceVideoName.textContent=transcriptionTarget.label;
    const sourceCaptionNote=document.getElementById('transcriptionSourceNote');
    if(sourceCaptionNote && transcriptionTarget)sourceCaptionNote.textContent=transcriptionTarget.allowed?transcriptionTarget.note:transcriptionTarget.reason;
    if(btnRunTranscription && transcriptionTarget)btnRunTranscription.disabled=transcriptionTarget.allowed===false || transcribeStarting || transcribeJobState?.status==='recovery_required' || !!(transcribeJobId && !terminalJobStates.has(transcribeJobState?.status));

    const dur = projectState.canonical_timeline ? projectState.canonical_timeline.duration_us / 1e6 : (projectState.video?.duration || 0);
    if (durationDisplay) {
      durationDisplay.textContent = formatTime(dur);
    }
    if (timelineTotalTimecode) {
      timelineTotalTimecode.textContent = formatSMPTETimecode(dur, 30);
    }
    const canvas = window.NeptuneTimelinePreview?.canvasDimensions(projectState);
    const fps = projectState.canonical_timeline ? projectState.canonical_timeline.fps_num / projectState.canonical_timeline.fps_den : Number(projectState.video?.fps || 0);
    const updateLabel = (id, text) => { const element = document.getElementById(id); if (element) element.textContent = text; };
    if (canvas) updateLabel('studioCanvasLabel', `${canvas.width} × ${canvas.height}`);
    if (canvas) {
      const gcd = (a, b) => b ? gcd(b, a % b) : a;
      const divisor = gcd(canvas.width, canvas.height);
      updateLabel('studioAspectLabel', `${canvas.width / divisor}:${canvas.height / divisor} · ${canvas.width}×${canvas.height}`);
    }
    updateLabel('studioFpsLabel', `${fps.toFixed(2)} FPS`);
    updateLabel('studioDurationLabel', `Duration: ${formatTime(dur)}`);
    const audioTracks = tracks.filter(track => track.kind === 'audio' && !track.muted);
    const audioItems = audioTracks.flatMap(track => track.items || []).filter(item => item.enabled !== false);
    const musicItems = audioItems.filter(item => (item.audio?.role || item.properties?.role) === 'bgm');
    const voices = audioItems.filter(item => (item.audio?.role || item.properties?.role) === 'voice');
    const soundtrackNames = musicItems.map(item => projectState.canonical_timeline.media[item.media_id]?.original_name).filter(Boolean);
    const legacyMusic = projectState.audio?.bgm_file?.split(/[\/\\]/).pop();
    updateLabel('studioMusicLabel', projectState.canonical_timeline ? (soundtrackNames.length ? `🎵 ${[...new Set(soundtrackNames)].join(' · ')}` : 'No soundtrack selected') : (legacyMusic ? `🎵 ${legacyMusic}` : 'No soundtrack selected'));
    updateLabel('studioVoiceLabel', projectState.canonical_timeline ? (voices.length ? `${voices.length} source audio segment${voices.length === 1 ? '' : 's'}` : 'No voice layer') : (projectState.video?.has_audio ? 'Source audio' : 'No source audio'));
    updateLabel('studioAudioLabel', projectState.canonical_timeline ? 'Canonical soundtrack mix' : (legacyMusic || projectState.video?.has_audio ? 'Source / soundtrack audio' : 'Silent project'));
    updateLabel('projectNameDisplay', projectState.project_name || 'Untitled project');

    // Subtitle Style Inspector
    const style = projectState.global_subtitle_style || {};
    if (fontSizeSlider) fontSizeSlider.value = style.font_size || 105;
    if (fontSizeValue) fontSizeValue.textContent = `${style.font_size || 105} px`;
    if (positionYSlider) positionYSlider.value = style.position_y || 1050;
    if (positionYValue) positionYValue.textContent = `${style.position_y || 1050} px`;
    if (textColorPicker) textColorPicker.value = style.text_color || '#FFFFFF';

    if (btnToggleBold) btnToggleBold.classList.toggle('active', !!style.bold);
    if (btnToggleItalic) btnToggleItalic.classList.toggle('active', !!style.italic);
    if (btnToggleUnderline) btnToggleUnderline.classList.toggle('active', !!style.underline);

    fontButtons.forEach(btn => {
      btn.classList.toggle('active', btn.dataset.font === (style.font_family || 'Georgia'));
    });

    if (style.template_name) {
      templateCards.forEach(c => c.classList.toggle('active', c.dataset.template === style.template_name));
    }

    alignButtons.forEach(btn => {
      btn.classList.toggle('active', btn.dataset.align === (style.align || 'center'));
    });

    posButtons.forEach(btn => {
      btn.classList.toggle('active', parseInt(btn.dataset.y) === (style.position_y || 1050));
    });

    colorPresets.forEach(preset => {
      preset.classList.toggle('active', preset.dataset.color?.toLowerCase() === (style.text_color || '#FFFFFF').toLowerCase());
    });

    refreshCanonicalAudio();

    // Heading
    const hdg = projectState.heading || {};
    if (headingToggle) headingToggle.checked = hdg.enabled !== false;
    if (headingTitleInput) headingTitleInput.value = hdg.title || '';
    if (headingSubtitleInput) headingSubtitleInput.value = hdg.subtitle || '';

    renderTranscriptList();
    renderOverlaysList();
  }

  // -------------------------------------------------------------
  // 2. Inspector Tab Navigation & Workspace Mode Switcher
  // -------------------------------------------------------------
  function switchStep(stepNum) {
    const activeStep = (stepNum === 2) ? 1 : stepNum;
    stepButtons.forEach(btn => {
      const isBtnActive = parseInt(btn.dataset.step) === stepNum || (stepNum === 2 && parseInt(btn.dataset.step) === 1);
      btn.classList.toggle('active', isBtnActive);
      if (btn.hasAttribute('aria-selected')) {
        btn.setAttribute('aria-selected', isBtnActive ? 'true' : 'false');
      }
    });

    workspaceModeBtns.forEach(btn => {
      const isWsActive = parseInt(btn.dataset.step) === activeStep;
      btn.classList.toggle('active', isWsActive);
      if (btn.hasAttribute('aria-selected')) {
        btn.setAttribute('aria-selected', isWsActive ? 'true' : 'false');
      }
    });

    workflowStepViews.forEach(view => {
      const isPaneActive = view.id === `stepView${activeStep}`;
      view.classList.toggle('active', isPaneActive);
    });
  }

  stepButtons.forEach(btn => {
    btn.addEventListener('click', () => switchStep(parseInt(btn.dataset.step)));
  });

  workspaceModeBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      if (btn.id === 'wsBtnAIDirector') {
        if (btnAutoAIEdit) {
          btnAutoAIEdit.click();
        }
      } else {
        const step = parseInt(btn.dataset.step);
        if (step) switchStep(step);
      }
    });
  });

  btnNextSteps.forEach(btn => {
    btn.addEventListener('click', () => switchStep(parseInt(btn.dataset.next)));
  });

  btnPrevSteps.forEach(btn => {
    btn.addEventListener('click', () => switchStep(parseInt(btn.dataset.prev)));
  });

  // Desktop Editing Tool Palette (Selection, Razor Cut, Slip, Type, Hand)
  const paletteTools = document.querySelectorAll('.palette-tool-btn');
  function setEditingTool(toolName) {
    activeEditingTool = toolName;
    paletteTools.forEach(btn => {
      const isActive = btn.id.toLowerCase() === `tool${toolName.toLowerCase()}`;
      btn.classList.toggle('active', isActive);
    });
    document.body.classList.remove('tool-razor-active', 'tool-hand-active', 'tool-type-active', 'tool-slip-active');
    if (toolName !== 'select') {
      document.body.classList.add(`tool-${toolName}-active`);
    }
  }

  paletteTools.forEach(tool => {
    tool.addEventListener('click', () => {
      const toolName = tool.id.replace('tool', '').toLowerCase();
      setEditingTool(toolName);
    });
  });

  // Timeline Secondary Tools: Snapping, Razor Split, Delete
  if (btnSnapToggle) {
    btnSnapToggle.addEventListener('click', () => {
      isSnappingEnabled = !isSnappingEnabled;
      btnSnapToggle.classList.toggle('active', isSnappingEnabled);
    });
  }

  if (btnRazorSplit) {
    btnRazorSplit.addEventListener('click', () => {
      if (splitSelectedVideo()) return;
      const curTime = getTimelineTime();
      // Split subtitle if under playhead
      const subIdx = projectState?.subtitles?.findIndex(s => curTime > s.start + 0.2 && curTime < s.end - 0.2);
      if (subIdx !== -1 && subIdx !== undefined) {
        const orig = projectState.subtitles[subIdx];
        const oldEnd = orig.end;
        orig.end = parseFloat(curTime.toFixed(2));
        const newSub = {
          id: Date.now(),
          start: parseFloat(curTime.toFixed(2)),
          end: oldEnd,
          text: orig.text + " (Pt 2)",
          style: { ...orig.style }
        };
        projectState.subtitles.splice(subIdx + 1, 0, newSub);
        renderTranscriptList();
        renderTimeline();
        saveProjectState(`Split subtitle at ${formatTime(curTime)}`);
        return;
      }

      // Split visual overlay if under playhead
      const ovIdx = projectState?.overlays?.findIndex(o => curTime > o.start + 0.2 && curTime < o.end - 0.2);
      if (ovIdx !== -1 && ovIdx !== undefined) {
        const origOv = projectState.overlays[ovIdx];
        const oldEnd = origOv.end;
        origOv.end = parseFloat(curTime.toFixed(2));
        const newOv = {
          ...origOv,
          id: "ov_" + Date.now(),
          start: parseFloat(curTime.toFixed(2)),
          end: oldEnd,
          name: origOv.name + " (Split)"
        };
        projectState.overlays.splice(ovIdx + 1, 0, newOv);
        renderOverlaysList();
        renderTimeline();
        saveProjectState(`Split visual overlay at ${formatTime(curTime)}`);
        return;
      }

      alert(`Razor Split: Playhead is at ${formatTime(curTime)}. Position the playhead over an active subtitle or B-roll to split.`);
    });
  }

  if (btnRippleDelete) {
    btnRippleDelete.addEventListener('click', () => {
      if(selectedCanonicalObject && window.NeptuneCanonicalView.find(projectState,selectedCanonicalObject)?.type!=='video')return;
      const selected = selectedVideoItem();
      if (selected) {
        applyTimelineAction({ action_type: 'REMOVE_ITEM', target_ids: [selected.item_id] },
          'Deleted selected source clip (timeline gap retained)');
        return;
      }
      const curTime = getTimelineTime();
      const subIdx = projectState?.subtitles?.findIndex(s => curTime >= s.start && curTime <= s.end);
      if (subIdx !== -1 && subIdx !== undefined) {
        const removed = projectState.subtitles.splice(subIdx, 1)[0];
        renderTranscriptList();
        renderTimeline();
        saveProjectState(`Deleted subtitle "${removed.text.substring(0, 15)}..."`);
        return;
      }
      const ovIdx = projectState?.overlays?.findIndex(o => curTime >= o.start && curTime <= o.end);
      if (ovIdx !== -1 && ovIdx !== undefined) {
        const removed = projectState.overlays.splice(ovIdx, 1)[0];
        renderOverlaysList();
        renderTimeline();
        saveProjectState(`Deleted visual overlay "${removed.name}"`);
        return;
      }
      alert('No clip selected under playhead to delete.');
    });
  }

  // Timeline Zoom Engine
  function setTimelineZoom(zoomVal) {
    timelineZoom = Math.max(0.5, Math.min(3.0, zoomVal));
    if (timelineTracksWrapper) {
      timelineTracksWrapper.style.width = `${timelineZoom * 100}%`;
    }
    if (zoomLevelText) {
      zoomLevelText.textContent = `${Math.round(timelineZoom * 100)}%`;
    }
    if (timelineZoomSlider) {
      timelineZoomSlider.value = Math.round(timelineZoom * 100);
    }
    renderTimeline();
  }

  if (timelineZoomSlider) {
    timelineZoomSlider.addEventListener('input', (e) => {
      setTimelineZoom(parseInt(e.target.value) / 100);
    });
  }
  if (btnZoomIn) {
    btnZoomIn.addEventListener('click', () => setTimelineZoom(timelineZoom + 0.25));
  }
  if (btnZoomOut) {
    btnZoomOut.addEventListener('click', () => setTimelineZoom(timelineZoom - 0.25));
  }
  if (btnFitTimeline) {
    btnFitTimeline.addEventListener('click', () => setTimelineZoom(1.0));
  }

  async function toggleCanonicalLock(kind) {
    if (isDirty) { showToast('Save pending edits before changing locks', '🔒'); return; }
    try {
      const response = await revisionFetch('/api/timeline');
      const snapshot = await response.json();
      const track = snapshot.timeline.tracks.find(t => t.kind === kind);
      const result = await revisionFetch('/api/edit-plan/apply', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({expected_revision: projectState.revision, actions: [{
          action_type: track.locked ? 'UNLOCK_TRACK' : 'LOCK_TRACK', target_ids: [track.track_id]
        }]})
      });
      if (!result.ok) throw new Error(await result.text());
      await initProject();
    } catch (error) { showToast(`Lock change failed: ${error.message}`, '🔒'); }
  }

  // Track Header Actions (Mute, Solo, Lock, Visibility)
  function syncPreviewMonitorButtons() {
    document.getElementById('previewCaptions')?.setAttribute('aria-pressed', String(trackVisV2));
    document.getElementById('previewVisuals')?.setAttribute('aria-pressed', String(trackVisV1));
  }
  document.getElementById('previewCaptions')?.addEventListener('click', () => btnToggleVisV2?.click());
  document.getElementById('previewVisuals')?.addEventListener('click', () => btnToggleVisV1?.click());
  if (btnToggleVisV2) {
    btnToggleVisV2.addEventListener('click', () => {
      trackVisV2 = !trackVisV2;
      timelinePreview?.setMonitorVisibility?.({captions: trackVisV2, overlays: trackVisV1});
      btnToggleVisV2.classList.toggle('active', trackVisV2);
      btnToggleVisV2.style.opacity = trackVisV2 ? '1' : '0.4';
      syncPreviewMonitorButtons();
      markCanvasDirty();
    });
  }
  if (btnLockV2) {
    btnLockV2.addEventListener('click', () => {
      toggleCanonicalLock('overlay');
    });
  }
  if (btnToggleVisV1) {
    btnToggleVisV1.addEventListener('click', () => {
      trackVisV1 = !trackVisV1;
      timelinePreview?.setMonitorVisibility?.({captions: trackVisV2, overlays: trackVisV1});
      btnToggleVisV1.classList.toggle('active', trackVisV1);
      btnToggleVisV1.style.opacity = trackVisV1 ? '1' : '0.4';
      syncPreviewMonitorButtons();
      markCanvasDirty();
    });
  }
  if (btnLockV1) {
    btnLockV1.addEventListener('click', () => {
      toggleCanonicalLock('video');
    });
  }
  if (btnMuteA1) {
    btnMuteA1.addEventListener('click', () => {
      if (blockLegacyAudioEdit()) return;
      voiceMonitor().muted = !voiceMonitor().muted;
      btnMuteA1.classList.toggle('active-mute', voiceMonitor().muted);
    });
  }
  if (btnSoloA1) {
    btnSoloA1.addEventListener('click', () => {
      if (blockLegacyAudioEdit()) return;
      if (bgmAudio) bgmAudio.muted = !bgmAudio.muted;
      btnSoloA1.classList.toggle('active-solo');
    });
  }
  if (btnLockA1) {
    btnLockA1.addEventListener('click', () => {
      toggleCanonicalLock('audio');
    });
  }
  if (btnMuteA2) {
    btnMuteA2.addEventListener('click', () => {
      if (blockLegacyAudioEdit()) return;
      if (bgmAudio) {
        bgmAudio.muted = !bgmAudio.muted;
        btnMuteA2.classList.toggle('active-mute', bgmAudio.muted);
      }
    });
  }
  if (btnSoloA2) {
    btnSoloA2.addEventListener('click', () => {
      if (blockLegacyAudioEdit()) return;
      voiceMonitor().muted = !voiceMonitor().muted;
      btnSoloA2.classList.toggle('active-solo');
    });
  }
  if (btnLockA2) {
    btnLockA2.addEventListener('click', () => {
      toggleCanonicalLock('audio');
    });
  }

  // Audio Level VU Meter Dynamics
  const vuL = document.getElementById('vuMeterL');
  const vuR = document.getElementById('vuMeterR');
  const vuText = document.getElementById('vuLevelDbText');

  function updateVUMeters(isPlaying, volume) {
    if (!vuL || !vuR) return;
    if (isPlaying) {
      const now = Date.now();
      const baseL = Math.min(96, Math.max(15, (Math.sin(now / 85) * 20 + Math.cos(now / 130) * 14 + 54) * (volume || 0.85)));
      const baseR = Math.min(96, Math.max(15, (Math.cos(now / 105) * 18 + Math.sin(now / 150) * 15 + 50) * (volume || 0.85)));
      const wL = `${baseL.toFixed(1)}%`;
      const wR = `${baseR.toFixed(1)}%`;
      if (wL !== lastVUPctL) {
        vuL.style.width = wL;
        lastVUPctL = wL;
      }
      if (wR !== lastVUPctR) {
        vuR.style.width = wR;
        lastVUPctR = wR;
      }
      if (vuText) {
        const db = (-28 + (baseL / 100) * 22).toFixed(1);
        const textStr = `${db > 0 ? '+' : ''}${db} dBFS`;
        if (textStr !== lastVUText) {
          vuText.textContent = textStr;
          lastVUText = textStr;
        }
      }
    } else {
      if (lastVUPctL !== '6%') {
        vuL.style.width = '6%';
        vuR.style.width = '6%';
        lastVUPctL = '6%';
        lastVUPctR = '6%';
      }
      if (vuText && lastVUText !== '-inf dBFS') {
        vuText.textContent = '-inf dBFS';
        lastVUText = '-inf dBFS';
      }
    }
  }

  // -------------------------------------------------------------
  // 3. Step 1: Whisper AI Subtitle Generation (Handled in Section 13 below)
  // -------------------------------------------------------------

  // -------------------------------------------------------------
  // 4. Real-Time Performance-Optimized Canvas Overlay Renderer
  // -------------------------------------------------------------
  let headingCanvasCache = null;
  let lastHeadingKey = "";

  // Performance-optimized render loop state
  let needsCanvasRedraw = true;
  let renderLoopStarted = false;
  let lastRenderedTime = -1;
  let lastFormattedCurTime = "";
  let lastFormattedDuration = "";
  let lastPlayheadPct = -1;
  let lastVUPausedState = null;
  let lastVUPctL = "";
  let lastVUPctR = "";
  let lastVUText = "";

  function markCanvasDirty() {
    needsCanvasRedraw = true;
  }

  const SUBTITLE_FONT_MAP = {
    'Montserrat': "'Montserrat', sans-serif",
    'Poppins': "'Poppins', sans-serif",
    'Bebas Neue': "'Bebas Neue', sans-serif",
    'Anton': "'Anton', sans-serif",
    'Playfair': "'Playfair Display', serif",
    'Bodoni': "'Bodoni Moda', serif",
    'Inter': "'Inter', sans-serif",
    'JetBrains Mono': "'JetBrains Mono', monospace",
    'Georgia': "Georgia, serif",
    'Arial': "Arial, sans-serif"
  };

  function formatSMPTETimecode(seconds, fps = 30) {
    if (isNaN(seconds) || seconds < 0) seconds = 0;
    const totalFrames = Math.floor(seconds * fps);
    const frames = totalFrames % fps;
    const totalSeconds = Math.floor(seconds);
    const secs = totalSeconds % 60;
    const mins = Math.floor(totalSeconds / 60) % 60;
    const hours = Math.floor(totalSeconds / 3600);
    return `${hours.toString().padStart(2, '0')}:${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}:${frames.toString().padStart(2, '0')}`;
  }

  function startRealTimeRenderLoop() {
    if (renderLoopStarted) return;
    renderLoopStarted = true;
    function renderFrame() {
      const isPlaying = isTimelinePlaying();
      const curTime = getTimelineTime();
      const duration = getTimelineDuration() || 0;

      // 1. Throttle timecode text updates to only when formatted strings actually change
      const curTimeFormatted = formatTime(curTime);
      if (curTimeFormatted !== lastFormattedCurTime) {
        lastFormattedCurTime = curTimeFormatted;
        if (currentTimeDisplay) currentTimeDisplay.textContent = curTimeFormatted;
        if (currentTimeCueBadge) currentTimeCueBadge.textContent = `At ${curTimeFormatted}`;
        if (timelinePlayheadTimecode) {
          timelinePlayheadTimecode.textContent = formatSMPTETimecode(curTime, 30);
        }
      }

      const durFormatted = formatTime(duration);
      if (durFormatted !== lastFormattedDuration) {
        lastFormattedDuration = durFormatted;
        if (durationDisplay) durationDisplay.textContent = durFormatted;
        if (timelineTotalTimecode) {
          timelineTotalTimecode.textContent = formatSMPTETimecode(duration, 30);
        }
      }

      // 2. Synchronize playhead position smoothly without style thrashing
      if (!isDraggingPlayhead && timelinePlayhead && duration > 0) {
        const pct = (curTime / duration) * 100;
        if (Math.abs(pct - lastPlayheadPct) > 0.04) {
          lastPlayheadPct = pct;
          timelinePlayhead.style.left = `${pct.toFixed(2)}%`;
        }
      }

      // 3. Stereo VU Meters: animate when playing, idle once on pause
      if (isPlaying) {
        updateVUMeters(true, videoPlayer.volume);
        lastVUPausedState = false;
      } else if (lastVUPausedState !== true) {
        updateVUMeters(false, videoPlayer.volume);
        lastVUPausedState = true;
      }

      // 4. Dirty-checked Canvas Rendering: only redraw when playing & frame advanced, or dirty
      const timeAdvanced = Math.abs(curTime - lastRenderedTime) >= 0.015;
      const isInteracting = isDraggingSubtitle || isHoveringSubtitle;
      const shouldRedraw = needsCanvasRedraw || (isPlaying && timeAdvanced) || isInteracting;

      if (shouldRedraw) {
        lastRenderedTime = curTime;
        needsCanvasRedraw = false;

        ctx.clearRect(0, 0, overlayCanvas.width, overlayCanvas.height);
        currentSubtitleBBox = null;

        if (projectState && !timelinePreview?.rendersNativeText?.()) {
          // Active Visual / Solid Color Overlay (Respects V1 visibility)
          const activeOv = projectState.overlays?.find(ov => curTime >= ov.start && curTime <= ov.end);
          if (activeOv && trackVisV1) {
            drawVisualOverlay(activeOv, curTime);
          }

          // Active Subtitle (Respects V2 visibility)
          const activeSub = projectState.subtitles?.find(sub => curTime >= sub.start && curTime <= sub.end);
          if (activeSub && trackVisV2) {
            drawSubtitle(activeSub, curTime);
          }

          // Floating Heading Banner (Skip drawing if source video already has burnt-in heading)
          const isBurntIn = projectState.video?.source_file?.includes('_with_heading') || projectState.video?.original_name?.includes('_with_heading');
          if (projectState.heading?.enabled !== false && !isBurntIn) {
            drawHeadingBanner(projectState.heading);
          }

          // Interactive Mouse Drag Handle
          if (currentSubtitleBBox && (isHoveringSubtitle || isDraggingSubtitle)) {
            drawSubtitleSelectionBox(currentSubtitleBBox);
          }
        }
      }

      requestAnimationFrame(renderFrame);
    }
    requestAnimationFrame(renderFrame);
  }

  function drawVisualOverlay(ov, curTime) {
    if (!trackVisV1) return;
    const dur = ov.end - ov.start;
    const progress = Math.min(1.0, Math.max(0.0, (curTime - ov.start) / dur));
    const fadeDur = dur < 1.0 ? 0.12 : 0.18;
    
    let alpha = 1.0;
    if (curTime < ov.start + fadeDur) {
      alpha = (curTime - ov.start) / fadeDur;
    } else if (curTime > ov.end - fadeDur) {
      alpha = (ov.end - curTime) / fadeDur;
    }
    alpha = Math.max(0.0, Math.min(1.0, alpha));

    ctx.save();
    ctx.globalAlpha = alpha;

    if (ov.type === 'solid_color') {
      ctx.fillStyle = ov.color || '#F7ACCA';
      ctx.fillRect(0, 0, overlayCanvas.width, overlayCanvas.height);
    } else if (ov.type === 'image' && preloadedAssets[ov.id]) {
      const img = preloadedAssets[ov.id];
      if (img.complete && img.naturalWidth > 0) {
        const scale = 1.0 + 0.08 * progress;
        const w = overlayCanvas.width * scale;
        const h = overlayCanvas.height * scale;
        const x = (overlayCanvas.width - w) / 2;
        const y = (overlayCanvas.height - h) / 2;
        ctx.drawImage(img, x, y, w, h);
      }
    } else if (ov.type === 'video' && preloadedAssets[ov.id]) {
      const vid = preloadedAssets[ov.id];
      const offset = Math.max(0, curTime - ov.start);
      if (Math.abs(vid.currentTime - offset) > 0.25) {
        vid.currentTime = offset;
      }
      if (isTimelinePlaying() && vid.paused) {
        vid.play().catch(() => {});
      } else if (!isTimelinePlaying() && !vid.paused) {
        vid.pause();
      }
      if (vid.readyState >= 2) {
        const vw = vid.videoWidth || overlayCanvas.width;
        const vh = vid.videoHeight || overlayCanvas.height;
        const targetAspect = overlayCanvas.width / overlayCanvas.height;
        const srcAspect = vw / vh;
        let sx = 0, sy = 0, sw = vw, sh = vh;
        if (srcAspect > targetAspect) {
          sw = vh * targetAspect;
          sx = (vw - sw) / 2;
        } else {
          sh = vw / targetAspect;
          sy = (vh - sh) / 2;
        }
        ctx.drawImage(vid, sx, sy, sw, sh, 0, 0, overlayCanvas.width, overlayCanvas.height);
      }
    }
    ctx.restore();
  }

  function drawSubtitle(sub, curTime) {
    if (sub.style?.caption_design_v1) return; // Native shaped caption; no Canvas fallback font/layout.
    if (!trackVisV2) return;
    const style = sub.style || projectState.global_subtitle_style || {};
    let text = sub.text || '';
    if (style.uppercase) text = text.toUpperCase();
    if (!text) return;

    ctx.save();

    const isBold = style.bold ? 'bold ' : '';
    const isItalic = style.italic ? 'italic ' : '';
    const fontSize = style.font_size || 105;
    
    const famKey = style.font_family || 'Georgia';
    const fontFamily = SUBTITLE_FONT_MAP[famKey] || (famKey.includes(',') ? famKey : `'${famKey}', sans-serif`);

    ctx.font = `${isItalic}${isBold}${fontSize}px ${fontFamily}`;
    const textWidth = ctx.measureText(text).width;
    const textHeight = fontSize * 0.9;

    let x = (overlayCanvas.width - textWidth) / 2;
    if (style.align === 'left') x = 80;
    if (style.align === 'right') x = overlayCanvas.width - textWidth - 80;
    const y = style.position_y || 1050;

    // Record bounding box for direct mouse interaction
    currentSubtitleBBox = {
      x: x - 20,
      y: y - textHeight - 10,
      w: textWidth + 40,
      h: textHeight + 30,
      sub: sub
    };

    if (style.active_badge && sub.words && sub.words.length > 0) {
      drawKaraokeSubtitle(sub, curTime, x, y, style, fontSize, fontFamily);
    } else {
      if (style.glow) {
        ctx.shadowColor = style.text_color || '#00F5D4';
        ctx.shadowBlur = 14;
      } else if (style.text_shadow) {
        ctx.shadowColor = '#000000';
        ctx.shadowBlur = 4;
        ctx.shadowOffsetX = 3;
        ctx.shadowOffsetY = 3;
      }

      ctx.fillStyle = style.text_color || '#FFFFFF';
      ctx.fillText(text, x, y);

      if (style.underline) {
        ctx.strokeStyle = style.text_color || '#FFFFFF';
        ctx.lineWidth = 4;
        ctx.beginPath();
        ctx.moveTo(x, y + 10);
        ctx.lineTo(x + textWidth, y + 10);
        ctx.stroke();
      }
    }

    ctx.restore();
  }

  function drawKaraokeSubtitle(sub, curTime, startX, y, style, fontSize, fontFamily) {
    const words = sub.words;
    let curX = startX;
    const spaceW = ctx.measureText(" ").width;

    words.forEach(wObj => {
      let wText = wObj.word || '';
      if (style.uppercase) wText = wText.toUpperCase();
      const wWidth = ctx.measureText(wText).width;
      const isActive = curTime >= wObj.start && curTime <= wObj.end;

      if (isActive) {
        const padX = 20;
        const padY = 12;
        ctx.fillStyle = style.highlight_color || "#EB0F6E";
        ctx.beginPath();
        ctx.roundRect(curX - padX, y - fontSize * 0.85 - padY, wWidth + padX * 2, fontSize + padY * 2, 20);
        ctx.fill();

        ctx.fillStyle = style.active_text_color || "#FFFFFF";
        ctx.fillText(wText, curX, y);
      } else {
        if (style.glow) {
          ctx.shadowColor = style.text_color || '#00F5D4';
          ctx.shadowBlur = 10;
        } else if (style.text_shadow) {
          ctx.shadowColor = '#000000';
          ctx.shadowBlur = 3;
          ctx.shadowOffsetX = 2;
          ctx.shadowOffsetY = 2;
        }
        ctx.fillStyle = style.text_color || "rgba(255, 255, 255, 0.85)";
        ctx.fillText(wText, curX, y);
        ctx.shadowColor = 'transparent';
        ctx.shadowBlur = 0;
        ctx.shadowOffsetX = 0;
        ctx.shadowOffsetY = 0;
      }

      curX += wWidth + spaceW;
    });
  }

  function drawSubtitleSelectionBox(bbox) {
    ctx.save();
    ctx.strokeStyle = "#00F5D4";
    ctx.lineWidth = 4;
    ctx.setLineDash([8, 6]);
    ctx.strokeRect(bbox.x, bbox.y, bbox.w, bbox.h);

    ctx.fillStyle = "#00F5D4";
    ctx.setLineDash([]);
    const handleSize = 14;
    ctx.fillRect(bbox.x - handleSize/2, bbox.y - handleSize/2, handleSize, handleSize);
    ctx.fillRect(bbox.x + bbox.w - handleSize/2, bbox.y - handleSize/2, handleSize, handleSize);
    ctx.fillRect(bbox.x - handleSize/2, bbox.y + bbox.h - handleSize/2, handleSize, handleSize);
    ctx.fillRect(bbox.x + bbox.w - handleSize/2, bbox.y + bbox.h - handleSize/2, handleSize, handleSize);

    ctx.fillStyle = "rgba(0, 245, 212, 0.9)";
    ctx.font = "bold 28px 'Plus Jakarta Sans', sans-serif";
    ctx.fillText("🖱️ Drag with mouse to reposition", bbox.x, bbox.y - 14);

    ctx.restore();
  }

  function drawHeadingBanner(headingCfg) {
    const topText = headingCfg.title || "";
    const subText = headingCfg.subtitle || "";
    const pillY = headingCfg.top_offset || 120;
    const key = `${topText}|${subText}|${pillY}|${overlayCanvas.width}`;

    if (!headingCanvasCache || lastHeadingKey !== key) {
      lastHeadingKey = key;
      headingCanvasCache = document.createElement("canvas");
      headingCanvasCache.width = overlayCanvas.width;
      headingCanvasCache.height = 320;
      const hctx = headingCanvasCache.getContext("2d");

      hctx.font = "700 66px Inter, -apple-system, BlinkMacSystemFont, sans-serif";
      const topW = hctx.measureText(topText).width + 90;
      const pillX = (overlayCanvas.width - topW) / 2;
      const pillH = 92;

      hctx.save();
      hctx.shadowColor = "rgba(0, 0, 0, 0.3)";
      hctx.shadowBlur = 14;
      hctx.shadowOffsetY = 4;
      hctx.fillStyle = headingCfg.pill_bg || "rgba(255, 220, 230, 0.95)";
      hctx.beginPath();
      hctx.roundRect(pillX, pillY, topW, pillH, 46);
      hctx.fill();
      hctx.restore();

      hctx.fillStyle = headingCfg.title_color || "#B40028";
      hctx.textAlign = "center";
      hctx.textBaseline = "middle";
      hctx.fillText(topText, overlayCanvas.width / 2, pillY + pillH / 2);

      hctx.save();
      hctx.font = "800 44px Inter, -apple-system, BlinkMacSystemFont, sans-serif";
      hctx.textAlign = "center";
      hctx.textBaseline = "middle";
      hctx.shadowColor = "rgba(0, 0, 0, 0.85)";
      hctx.shadowBlur = 10;
      hctx.shadowOffsetY = 2;
      hctx.fillStyle = "#FFFFFF";
      hctx.fillText(subText, overlayCanvas.width / 2, pillY + pillH + 46);
      hctx.restore();
    }

    ctx.drawImage(headingCanvasCache, 0, 0);
  }

  // -------------------------------------------------------------
  // 5. Direct Mouse Drag & Drop for Subtitle on Canvas
  // -------------------------------------------------------------
  function getCanvasCoords(e) {
    const rect = overlayCanvas.getBoundingClientRect();
    const scaleX = overlayCanvas.width / rect.width;
    const scaleY = overlayCanvas.height / rect.height;
    return {
      x: (e.clientX - rect.left) * scaleX,
      y: (e.clientY - rect.top) * scaleY
    };
  }

  overlayCanvas.addEventListener('mousemove', (e) => {
    const pos = getCanvasCoords(e);

    if (isDraggingSubtitle && currentSubtitleBBox?.sub) {
      const deltaY = pos.y - dragStartY;
      const newY = Math.round(Math.max(20, Math.min(overlayCanvas.height - 20, initialSubtitleY + deltaY)));
      
      const sub = currentSubtitleBBox.sub;
      if (!sub.style) sub.style = {};
      sub.style.position_y = newY;
      
      if (projectState.global_subtitle_style) {
        projectState.global_subtitle_style.position_y = newY;
      }
      
      positionYSlider.value = newY;
      positionYValue.textContent = `${newY} px`;
      markCanvasDirty();
      return;
    }

    if (currentSubtitleBBox) {
      const inside = pos.x >= currentSubtitleBBox.x && pos.x <= currentSubtitleBBox.x + currentSubtitleBBox.w &&
                     pos.y >= currentSubtitleBBox.y && pos.y <= currentSubtitleBBox.y + currentSubtitleBBox.h;
      if (isHoveringSubtitle !== inside) {
        isHoveringSubtitle = inside;
        overlayCanvas.style.cursor = inside ? 'move' : 'default';
        markCanvasDirty();
      }
    } else if (isHoveringSubtitle) {
      isHoveringSubtitle = false;
      overlayCanvas.style.cursor = 'default';
      markCanvasDirty();
    }
  });

  overlayCanvas.addEventListener('mousedown', (e) => {
    const pos = getCanvasCoords(e);
    if (currentSubtitleBBox) {
      const inside = pos.x >= currentSubtitleBBox.x && pos.x <= currentSubtitleBBox.x + currentSubtitleBBox.w &&
                     pos.y >= currentSubtitleBBox.y && pos.y <= currentSubtitleBBox.y + currentSubtitleBBox.h;
      if (inside) {
        isDraggingSubtitle = true;
        dragStartY = pos.y;
        initialSubtitleY = currentSubtitleBBox.sub.style?.position_y || 1050;
        markCanvasDirty();
        e.preventDefault();
      }
    }
  });

  window.addEventListener('mouseup', () => {
    if (isDraggingSubtitle) {
      isDraggingSubtitle = false;
      markCanvasDirty();
      const finalY = positionYSlider.value;
      saveProjectState(`Moved subtitle with mouse to Y=${finalY}px`);
    }
  });

  // -------------------------------------------------------------
  // 6. Step 2: Templates & Inspector Handlers
  // -------------------------------------------------------------
  templateCards.forEach(card => {
    card.addEventListener('click', () => {
      templateCards.forEach(c => c.classList.remove('active'));
      card.classList.add('active');

      const tmpl = card.dataset.template;
      let bundle = { template_name: tmpl };

      if (tmpl === 'hormozi_viral') {
        Object.assign(bundle, {
          font_family: 'Montserrat',
          bold: true,
          italic: false,
          underline: false,
          uppercase: true,
          font_size: 100,
          text_color: '#FFE600',
          highlight_color: '#00F5D4',
          active_text_color: '#000000',
          active_badge: true,
          position_y: 1250,
          align: 'center',
          glow: false,
          text_shadow: false
        });
        applyStyleBundle(bundle, 'Applied Template: Hormozi Viral Impact');
      } else if (tmpl === 'capcut_neon') {
        Object.assign(bundle, {
          font_family: 'Poppins',
          bold: true,
          italic: false,
          underline: false,
          uppercase: false,
          font_size: 96,
          text_color: '#00F5D4',
          highlight_color: '#FF007F',
          active_text_color: '#FFFFFF',
          active_badge: true,
          position_y: 1300,
          align: 'center',
          glow: true,
          text_shadow: false
        });
        applyStyleBundle(bundle, 'Applied Template: CapCut Neon Glow');
      } else if (tmpl === 'mrbeast_hype') {
        Object.assign(bundle, {
          font_family: 'Anton',
          bold: true,
          italic: false,
          underline: false,
          uppercase: true,
          font_size: 105,
          text_color: '#FACC15',
          highlight_color: '#EF4444',
          active_text_color: '#FFFFFF',
          active_badge: true,
          position_y: 1250,
          align: 'center',
          glow: false,
          text_shadow: true
        });
        applyStyleBundle(bundle, 'Applied Template: MrBeast Hype Impact');
      } else if (tmpl === 'ali_abdaal') {
        Object.assign(bundle, {
          font_family: 'Inter',
          bold: false,
          italic: false,
          underline: false,
          uppercase: false,
          font_size: 92,
          text_color: '#FFFFFF',
          highlight_color: '#FDE047',
          active_text_color: '#18181B',
          active_badge: true,
          position_y: 1100,
          align: 'center',
          glow: false,
          text_shadow: false
        });
        applyStyleBundle(bundle, 'Applied Template: Ali Abdaal Clean Highlighter');
      } else if (tmpl === 'bebas_punch') {
        Object.assign(bundle, {
          font_family: 'Bebas Neue',
          bold: true,
          italic: false,
          underline: false,
          uppercase: true,
          font_size: 110,
          text_color: '#FFFFFF',
          highlight_color: '#FB923C',
          active_text_color: '#000000',
          active_badge: true,
          position_y: 1300,
          align: 'center',
          glow: false,
          text_shadow: false
        });
        applyStyleBundle(bundle, 'Applied Template: Bebas Punch Condensed');
      } else if (tmpl === 'gold_bold') {
        Object.assign(bundle, {
          font_family: 'Playfair',
          bold: true,
          italic: true,
          underline: false,
          uppercase: false,
          font_size: 105,
          text_color: '#F59E0B',
          highlight_color: '#F59E0B',
          active_badge: false,
          position_y: 1150,
          align: 'center',
          glow: false,
          text_shadow: false
        });
        applyStyleBundle(bundle, 'Applied Template: Golden Luxury Glow');
      } else if (tmpl === 'cyberpunk_glitch') {
        Object.assign(bundle, {
          font_family: 'Bebas Neue',
          bold: true,
          italic: false,
          underline: false,
          uppercase: true,
          font_size: 105,
          text_color: '#C084FC',
          highlight_color: '#F43F5E',
          active_text_color: '#FFFFFF',
          active_badge: true,
          position_y: 1320,
          align: 'center',
          glow: true,
          text_shadow: false
        });
        applyStyleBundle(bundle, 'Applied Template: Cyberpunk 2077 Violet');
      } else if (tmpl === 'pure_white_serif') {
        Object.assign(bundle, {
          font_family: 'Georgia',
          bold: false,
          italic: true,
          underline: false,
          uppercase: false,
          font_size: 105,
          text_color: '#FFFFFF',
          highlight_color: '#EB0F6E',
          active_badge: false,
          position_y: 1150,
          align: 'center',
          glow: false,
          text_shadow: false
        });
        applyStyleBundle(bundle, 'Applied Template: Aesthetic Pure White Serif');
      } else if (tmpl === 'karaoke_badge') {
        Object.assign(bundle, {
          font_family: 'Georgia',
          bold: false,
          italic: true,
          underline: false,
          uppercase: false,
          font_size: 105,
          text_color: '#FFFFFF',
          highlight_color: '#EB0F6E',
          active_text_color: '#FFFFFF',
          active_badge: true,
          position_y: 1150,
          align: 'center',
          glow: false,
          text_shadow: false
        });
        applyStyleBundle(bundle, 'Applied Template: Dynamic Karaoke Magenta Pill');
      } else if (tmpl === 'viral_reels') {
        Object.assign(bundle, {
          font_family: 'Inter',
          bold: true,
          italic: false,
          underline: false,
          uppercase: true,
          font_size: 95,
          text_color: '#FFFFFF',
          highlight_color: '#00F5D4',
          active_badge: false,
          position_y: 1300,
          align: 'center',
          glow: false,
          text_shadow: false
        });
        applyStyleBundle(bundle, 'Applied Template: Viral TikTok / Reels Bold');
      } else if (tmpl === 'devin_terminal') {
        Object.assign(bundle, {
          font_family: 'JetBrains Mono',
          bold: true,
          italic: false,
          underline: false,
          uppercase: false,
          font_size: 88,
          text_color: '#10B981',
          highlight_color: '#065F46',
          active_text_color: '#A7F3D0',
          active_badge: false,
          position_y: 1250,
          align: 'center',
          glow: false,
          text_shadow: false
        });
        applyStyleBundle(bundle, 'Applied Template: Devin Terminal Monospace');
      } else if (tmpl === 'bodoni_editorial') {
        Object.assign(bundle, {
          font_family: 'Bodoni',
          bold: true,
          italic: true,
          underline: false,
          uppercase: false,
          font_size: 105,
          text_color: '#F8FAFC',
          highlight_color: '#E2E8F0',
          active_badge: false,
          position_y: 1180,
          align: 'center',
          glow: false,
          text_shadow: false
        });
        applyStyleBundle(bundle, 'Applied Template: Vogue Bodoni High Fashion');
      }
    });
  });

  function applyStyleBundle(bundle, desc) {
    if (projectState?.subtitles?.some(sub => sub.style?.caption_design_v1)) { showToast('Edit designed caption styles in Caption and text review.', '✍'); return; }
    if (!projectState.global_subtitle_style) projectState.global_subtitle_style = {};
    Object.assign(projectState.global_subtitle_style, bundle);
    projectState.subtitles?.forEach(s => {
      if (!s.style) s.style = {};
      Object.assign(s.style, bundle);
    });
    syncUIFromState();
    saveProjectState(desc);
  }

  function updateSubtitleStyle(prop, val, desc) {
    if (projectState?.subtitles?.some(sub => sub.style?.caption_design_v1)) { showToast('Edit designed caption styles in Caption and text review.', '✍'); syncUIFromState(); return; }
    if (!projectState) return;
    if (!projectState.global_subtitle_style) projectState.global_subtitle_style = {};
    projectState.global_subtitle_style[prop] = val;
    projectState.subtitles?.forEach(s => {
      if (!s.style) s.style = {};
      s.style[prop] = val;
    });
    saveProjectState(desc || `Updated subtitle ${prop}`);
  }

  fontButtons.forEach(btn => {
    btn.addEventListener('click', () => {
      fontButtons.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      updateSubtitleStyle('font_family', btn.dataset.font, `Font: ${btn.dataset.font}`);
    });
  });

  btnToggleBold.addEventListener('click', () => {
    btnToggleBold.classList.toggle('active');
    updateSubtitleStyle('bold', btnToggleBold.classList.contains('active'), 'Toggle Bold');
  });

  btnToggleItalic.addEventListener('click', () => {
    btnToggleItalic.classList.toggle('active');
    updateSubtitleStyle('italic', btnToggleItalic.classList.contains('active'), 'Toggle Italic');
  });

  btnToggleUnderline.addEventListener('click', () => {
    btnToggleUnderline.classList.toggle('active');
    updateSubtitleStyle('underline', btnToggleUnderline.classList.contains('active'), 'Toggle Underline');
  });

  alignButtons.forEach(btn => {
    btn.addEventListener('click', () => {
      alignButtons.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      updateSubtitleStyle('align', btn.dataset.align, `Align: ${btn.dataset.align}`);
    });
  });

  fontSizeSlider.addEventListener('input', (e) => {
    const val = parseInt(e.target.value);
    fontSizeValue.textContent = `${val} px`;
    updateSubtitleStyle('font_size', val, `Font Size: ${val}px`);
  });

  positionYSlider.addEventListener('input', (e) => {
    const val = parseInt(e.target.value);
    positionYValue.textContent = `${val} px`;
    updateSubtitleStyle('position_y', val, `Vertical Pos: ${val}px`);
    posButtons.forEach(b => b.classList.toggle('active', parseInt(b.dataset.y) === val));
  });

  posButtons.forEach(btn => {
    btn.addEventListener('click', () => {
      posButtons.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      const val = parseInt(btn.dataset.y);
      positionYSlider.value = val;
      positionYValue.textContent = `${val} px`;
      updateSubtitleStyle('position_y', val, `Position: ${btn.textContent}`);
    });
  });

  if (textColorPicker) {
    textColorPicker.addEventListener('input', (e) => {
      updateSubtitleStyle('text_color', e.target.value, `Color: ${e.target.value}`);
    });
  }

  colorPresets.forEach(preset => {
    preset.addEventListener('click', () => {
      colorPresets.forEach(p => p.classList.remove('active'));
      preset.classList.add('active');
      if (textColorPicker) textColorPicker.value = preset.dataset.color;
      updateSubtitleStyle('text_color', preset.dataset.color, `Color: ${preset.dataset.color}`);
    });
  });

  // -------------------------------------------------------------
  // 7. Step 3: Visual B-Rolls, AI Auto-Matcher & Media Library
  // -------------------------------------------------------------
  const btnAIAutoMatchBRoll = document.getElementById('btnAIAutoMatchBRoll');
  const brollCatalogList = document.getElementById('brollCatalogList');
  const catalogCountBadge = document.getElementById('catalogCountBadge');
  const brollCatalogSearch = document.getElementById('brollCatalogSearch');
  const modalTabLocal = document.getElementById('modalTabLocal');
  const modalTabPixabay = document.getElementById('modalTabPixabay');
  const modalLocalTabContent = document.getElementById('modalLocalTabContent');
  const modalPixabayTabContent = document.getElementById('modalPixabayTabContent');
  const modalLocalSearchInput = document.getElementById('modalLocalSearchInput');
  const modalLocalGrid = document.getElementById('modalLocalGrid');

  let brollCatalogData = [];
  let brollActiveFilter = 'all';

  // Load and render catalog of matching assets present in project
  window.loadBRollCatalog = async function() {
    try {
      const res = await revisionFetch('/api/broll/catalog');
      if (!res.ok) return;
      const data = await res.json();
      brollCatalogData = data.catalog || [];
      if (catalogCountBadge) {
        catalogCountBadge.textContent = `${brollCatalogData.length} clips`;
      }
      renderBRollCatalog();
      renderModalLocalGrid();
    } catch (err) {
      console.error('Failed to load B-roll catalog:', err);
    }
  };

  function renderBRollCatalog() {
    if (!brollCatalogList) return;
    brollCatalogList.innerHTML = '';

    const searchTerm = (brollCatalogSearch?.value || '').toLowerCase().trim();
    const activeOverlayFiles = new Set((projectState?.overlays || []).map(ov => ov.file));

    const filtered = brollCatalogData.filter(item => {
      // Filter tab
      if (brollActiveFilter === 'video' && item.type !== 'video') return false;
      if (brollActiveFilter === 'image' && item.type !== 'image') return false;
      if (brollActiveFilter === 'matched' && !item.id.startsWith('acc_')) return false;

      // Search query
      if (searchTerm) {
        const text = `${item.name} ${item.cue} ${item.reason} ${item.file}`.toLowerCase();
        if (!text.includes(searchTerm)) return false;
      }
      return true;
    });

    if (filtered.length === 0) {
      brollCatalogList.innerHTML = '<div style="text-align: center; color: var(--color-muted-gray); padding: 1.5rem 0.5rem; font-size: 0.75rem;">No matching B-roll clips found.</div>';
      return;
    }

    filtered.forEach(item => {
      const card = document.createElement('div');
      const isActive = activeOverlayFiles.has(item.file);
      card.className = `broll-card ${isActive ? 'active-on-timeline' : ''}`;

      const thumbHtml = item.type === 'video'
        ? `<video src="${item.preview_url}#t=0.5" preload="metadata" muted playsinline></video>`
        : `<img src="${item.preview_url}" alt="${escapeHtml(item.name)}" loading="lazy">`;

      const typeTagClass = item.type === 'video' ? 'tag-video' : 'tag-image';
      const typeLabel = item.type === 'video' ? 'Video' : 'Photo';

      card.innerHTML = `
        <div class="broll-card-thumb-wrap">
          ${thumbHtml}
          <span class="broll-type-tag ${typeTagClass}">${typeLabel}</span>
        </div>
        <div class="broll-card-body">
          <div class="broll-card-title" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</div>
          <div class="broll-card-position-badge" title="Recommended timeline placement">
            <span>🎯 ${formatTime(item.start)} - ${formatTime(item.end)}</span>
          </div>
          <div class="broll-card-cue" title="${escapeHtml(item.cue)}">💬 "${escapeHtml(item.cue)}"</div>
          <div class="broll-card-reason">${escapeHtml(item.reason)}</div>
          <div class="broll-card-actions">
            ${isActive ? `
              <span class="btn-broll-active-badge">✓ On Timeline</span>
              <button class="btn-sm btn-secondary btn-remove-broll" style="color: #ef4444; font-size: 0.65rem;" title="Remove from timeline">🗑️</button>
            ` : `
              <button class="btn-broll-add-best btn-add-best" title="Place at recommended time (${formatTime(item.start)} - ${formatTime(item.end)})">➕ Best Position</button>
              <button class="btn-broll-add-playhead btn-add-playhead" title="Insert at current playhead">📍 At Playhead</button>
            `}
          </div>
        </div>
      `;

      // Event Listeners for Card Actions
      const btnBest = card.querySelector('.btn-add-best');
      if (btnBest) {
        btnBest.addEventListener('click', async () => {
          btnBest.disabled = true;
          btnBest.textContent = 'Adding...';
          await addLocalClipToTimeline(item.file, item.start, item.end, item.name, item.effect);
        });
      }

      const btnPlayhead = card.querySelector('.btn-add-playhead');
      if (btnPlayhead) {
        btnPlayhead.addEventListener('click', async () => {
          btnPlayhead.disabled = true;
          btnPlayhead.textContent = 'Adding...';
          const cur = getTimelineTime();
          const dur = Math.max(1.5, item.end - item.start);
          await addLocalClipToTimeline(item.file, cur, cur + dur, item.name, item.effect);
        });
      }

      const btnRemove = card.querySelector('.btn-remove-broll');
      if (btnRemove) {
        btnRemove.addEventListener('click', async () => {
          const ov = (projectState?.overlays || []).find(o => o.file === item.file);
          if (ov) {
            await revisionFetch('/api/overlay/delete', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ overlay_id: ov.id })
            });
            await initProject();
          }
        });
      }

      brollCatalogList.appendChild(card);
    });
  }

  // Filter pills event binding
  document.querySelectorAll('.broll-filter-pill').forEach(pill => {
    pill.addEventListener('click', () => {
      document.querySelectorAll('.broll-filter-pill').forEach(p => p.classList.remove('active'));
      pill.classList.add('active');
      brollActiveFilter = pill.dataset.filter || 'all';
      renderBRollCatalog();
    });
  });

  if (brollCatalogSearch) {
    brollCatalogSearch.addEventListener('input', () => renderBRollCatalog());
  }

  // AI Autonomous B-Roll Auto-Matcher Button
  if (btnAIAutoMatchBRoll) {
    btnAIAutoMatchBRoll.addEventListener('click', async () => {
      btnAIAutoMatchBRoll.disabled = true;
      const origText = btnAIAutoMatchBRoll.innerHTML;
      btnAIAutoMatchBRoll.innerHTML = '<span>⚡ Auto-Matching Clips with Speech Cues...</span>';

      try {
        const res = await revisionFetch('/api/broll/auto_match', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ replace_existing: true })
        });
        const data = await res.json();

        if (data.status === 'success') {
          if (typeof showToast === 'function') {
            showToast(`✓ AI matched and placed ${data.added_count} B-roll clips across the timeline!`, '🤖');
          }
          await initProject();
          if (typeof loadBRollCatalog === 'function') loadBRollCatalog();
        } else {
          alert(`Auto-match notice: ${data.message || 'Could not complete auto-match'}`);
        }
      } catch (err) {
        alert(`Error running AI Auto-Match: ${err.message}`);
      } finally {
        btnAIAutoMatchBRoll.disabled = false;
        btnAIAutoMatchBRoll.innerHTML = origText;
      }
    });
  }

  async function addLocalClipToTimeline(fileName, start, end, name = '', motion = '') {
    try {
      const res = await revisionFetch('/api/broll/add_local', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          file_name: fileName,
          start: start,
          end: end,
          name: name,
          motion: motion
        })
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        alert(`Failed to add clip: ${err.message || 'Server error'}`);
        return;
      }
      if (typeof showToast === 'function') {
        showToast(`Added B-Roll '${name || fileName}' at ${formatTime(start)}`, '🎞');
      }
      await initProject();
      renderBRollCatalog();
    } catch (err) {
      alert(`Network error: ${err.message}`);
    }
  }

  // Render Project Asset Library tab inside searchModal
  function renderModalLocalGrid() {
    if (!modalLocalGrid) return;
    modalLocalGrid.innerHTML = '';

    const searchTerm = (modalLocalSearchInput?.value || '').toLowerCase().trim();
    const filtered = brollCatalogData.filter(item => {
      if (searchTerm) {
        const text = `${item.name} ${item.cue} ${item.file}`.toLowerCase();
        if (!text.includes(searchTerm)) return false;
      }
      return true;
    });

    if (filtered.length === 0) {
      modalLocalGrid.innerHTML = '<div style="grid-column: 1/-1; text-align: center; color: var(--text-muted);">No matching assets found.</div>';
      return;
    }

    filtered.forEach(item => {
      const card = document.createElement('div');
      card.className = 'pixabay-card';

      const thumbHtml = item.type === 'video'
        ? `<video src="${item.preview_url}#t=0.5" class="pixabay-thumb" muted playsinline></video>`
        : `<img src="${item.preview_url}" class="pixabay-thumb" alt="${escapeHtml(item.name)}">`;

      card.innerHTML = `
        ${thumbHtml}
        <div style="padding: 0.4rem; font-size: 0.72rem; line-height: 1.2;">
          <div style="font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">${escapeHtml(item.name)}</div>
          <div style="color: var(--text-muted); font-size: 0.65rem;">${item.type.toUpperCase()} · ${formatTime(item.start)}-${formatTime(item.end)}</div>
          <button class="btn-sm btn-primary btn-use-local" style="width: 100%; margin-top: 5px;">
            ${isAddOverlayMode ? '➕ Add at Time' : '✓ Use This Asset'}
          </button>
        </div>
      `;

      card.querySelector('.btn-use-local').addEventListener('click', async () => {
        if (isAddOverlayMode) {
          const start = parseFloat(modalStartSec.value) || getTimelineTime();
          const end = parseFloat(modalEndSec.value) || (start + (item.end - item.start || 2.5));
          const name = modalCueName.value.trim() || item.name;
          await addLocalClipToTimeline(item.file, start, end, name, item.effect);
        } else if (currentEditingOverlay) {
          currentEditingOverlay.file = item.file;
          currentEditingOverlay.type = item.type;
          currentEditingOverlay.name = item.name;
          await revisionFetch('/api/project', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              description: `Swapped visual for ${currentEditingOverlay.id}`,
              state: projectState
            })
          });
          await initProject();
        }
        searchModal.classList.remove('open');
      });

      modalLocalGrid.appendChild(card);
    });
  }

  if (modalLocalSearchInput) {
    modalLocalSearchInput.addEventListener('input', () => renderModalLocalGrid());
  }

  // Modal Source Tab Switcher
  if (modalTabLocal && modalTabPixabay) {
    modalTabLocal.addEventListener('click', () => {
      modalTabLocal.classList.add('active');
      modalTabPixabay.classList.remove('active');
      if (modalLocalTabContent) modalLocalTabContent.style.display = 'flex';
      if (modalPixabayTabContent) modalPixabayTabContent.style.display = 'none';
    });

    modalTabPixabay.addEventListener('click', () => {
      modalTabPixabay.classList.add('active');
      modalTabLocal.classList.remove('active');
      if (modalLocalTabContent) modalLocalTabContent.style.display = 'none';
      if (modalPixabayTabContent) modalPixabayTabContent.style.display = 'flex';
    });
  }

  btnOpenVisualAdder.addEventListener('click', () => {
    isAddOverlayMode = true;
    currentEditingOverlay = null;
    modalTitle.textContent = "⚡ Add B-Roll Media at Current Time";
    modalTimingRow.style.display = "flex";
    
    const curTime = getTimelineTime();
    modalStartSec.value = curTime.toFixed(1);
    modalEndSec.value = (curTime + 2.5).toFixed(1);
    modalCueName.value = "";
    if (modalSearchInput) modalSearchInput.value = "";
    if (modalLocalSearchInput) modalLocalSearchInput.value = "";

    // Default to Project Asset Library tab
    if (modalTabLocal) modalTabLocal.click();
    
    renderModalLocalGrid();
    searchModal.classList.add('open');
  });

  function renderOverlaysList() {
    overlaysList.innerHTML = '';
    if (!projectState?.overlays) return;

    if (overlayCountText) {
      overlayCountText.textContent = `${projectState.overlays.length}`;
    }

    projectState.overlays.forEach(ov => {
      const card = document.createElement('div');
      card.className = 'overlay-item-card';

      card.innerHTML = `
        <div class="card-time-row">
          <span>${formatTime(ov.start)} - ${formatTime(ov.end)}</span>
          <span style="color: var(--text-muted); font-size: 0.7rem;">${ov.type}</span>
        </div>
        <div style="font-weight: 700; font-size: 0.85rem; margin-bottom: 0.4rem;">${escapeHtml(ov.name)}</div>
        <div style="display: flex; gap: 0.4rem; align-items: center;">
          <button class="btn-sm btn-secondary btn-seek-ov">▶ Play</button>
          ${ov.type !== 'solid_color' ? `<button class="btn-sm btn-primary btn-search-pix">🔍 Swap</button>` : ''}
          <button class="btn-sm btn-secondary btn-del-ov" style="color: #ef4444; margin-left: auto;">🗑️</button>
        </div>
      `;

      card.querySelector('.btn-seek-ov').addEventListener('click', () => {
        seekTimelineTime(ov.start);
        playTimeline();
      });

      const btnPix = card.querySelector('.btn-search-pix');
      if (btnPix) {
        btnPix.addEventListener('click', () => {
          isAddOverlayMode = false;
          currentEditingOverlay = ov;
          modalTitle.textContent = `Swap Visual for "${ov.name}"`;
          modalTimingRow.style.display = "none";
          if (modalSearchInput) modalSearchInput.value = ov.word || ov.name;
          if (modalTabLocal) modalTabLocal.click();
          renderModalLocalGrid();
          searchModal.classList.add('open');
        });
      }

      card.querySelector('.btn-del-ov').addEventListener('click', async () => {
        if (confirm(`Delete visual overlay "${ov.name}"?`)) {
          await revisionFetch('/api/overlay/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ overlay_id: ov.id })
          });
          await initProject();
          renderBRollCatalog();
        }
      });

      overlaysList.appendChild(card);
    });

    renderBRollCatalog();
  }

  modalCloseBtn.addEventListener('click', () => searchModal.classList.remove('open'));
  modalSearchBtn.addEventListener('click', performPixabaySearch);
  modalSearchInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') performPixabaySearch();
  });

  async function performPixabaySearch() {
    const query = modalSearchInput.value.trim();
    const type = modalTypeSelect.value;
    if (!query) return;

    searchResultsGrid.innerHTML = '<div style="grid-column: 1/-1; text-align: center; color: var(--accent-cyan);">Searching Pixabay Library...</div>';

    try {
      const res = await revisionFetch(`/api/pixabay/search?query=${encodeURIComponent(query)}&type=${type}&orientation=vertical`);
      const data = await res.json();
      displayPixabayResults(data.results || [], type);
    } catch (err) {
      searchResultsGrid.innerHTML = `<div style="grid-column: 1/-1; text-align: center; color: #ef4444;">Search error: ${err.message}</div>`;
    }
  }

  function displayPixabayResults(results, type) {
    if (results.length === 0) {
      searchResultsGrid.innerHTML = '<div style="grid-column: 1/-1; text-align: center; color: var(--text-muted);">No results found.</div>';
      return;
    }

    searchResultsGrid.innerHTML = '';
    results.forEach(item => {
      const card = document.createElement('div');
      card.className = 'pixabay-card';

      card.innerHTML = `
        <img src="${item.preview || item.url}" class="pixabay-thumb" alt="Pixabay preview">
        <div style="padding: 0.5rem;">
          <button class="btn-sm btn-primary btn-use-pix" style="width: 100%;">
            ${isAddOverlayMode ? '➕ Add to Timeline' : '✓ Use This B-Roll'}
          </button>
        </div>
      `;

      card.querySelector('.btn-use-pix').addEventListener('click', async () => {
        const btn = card.querySelector('.btn-use-pix');
        btn.textContent = 'Downloading...';
        btn.disabled = true;

        try {
          let res;
          if (isAddOverlayMode) {
            const start = parseFloat(modalStartSec.value) || getTimelineTime();
            const end = parseFloat(modalEndSec.value) || (start + 2.5);
            const name = modalCueName.value.trim() || modalSearchInput.value.trim() || "Pixabay B-Roll";

            res = await revisionFetch('/api/pixabay/add_overlay', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                name: name,
                word: name,
                start: start,
                end: end,
                media_url: item.url,
                media_type: type
              })
            });
          } else {
            res = await revisionFetch('/api/pixabay/download', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                overlay_id: currentEditingOverlay.id,
                media_url: item.url,
                media_type: type
              })
            });
          }

          if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            alert(`Failed to apply media: ${err.message || 'Server error'}`);
            btn.textContent = isAddOverlayMode ? '➕ Add to Timeline' : '✓ Use This B-Roll';
            btn.disabled = false;
            return;
          }

          searchModal.classList.remove('open');
          await initProject();
          renderBRollCatalog();
        } catch (netErr) {
          alert(`Network error: ${netErr.message}`);
          btn.textContent = isAddOverlayMode ? '➕ Add to Timeline' : '✓ Use This B-Roll';
          btn.disabled = false;
        }
      });

      searchResultsGrid.appendChild(card);
    });
  }

  // -------------------------------------------------------------
  // 8. Step 4: Audio Mixer & Final Export Handlers
  // -------------------------------------------------------------
  bgmVolSlider.addEventListener('input', (e) => {
    if (blockLegacyAudioEdit()) return;
    const pct = parseInt(e.target.value);
    bgmVolValue.textContent = `${pct}%`;
    const vol = pct / 100.0;
    if (bgmAudio && !projectState.canonical_timeline) bgmAudio.volume = vol;
    if (projectState.audio) projectState.audio.bgm_volume = vol;
    saveProjectState(`BGM Volume: ${pct}%`);
  });

  voiceVolSlider.addEventListener('input', (e) => {
    if (blockLegacyAudioEdit()) return;
    const pct = parseInt(e.target.value);
    voiceVolValue.textContent = `${pct}%`;
    const vol = pct / 100.0;
    if (!projectState.canonical_timeline) videoPlayer.volume = Math.min(1.0, vol);
    if (projectState.audio) projectState.audio.voice_volume = vol;
    saveProjectState(`Voice Volume: ${pct}%`);
  });

  if (headingToggle) {
    headingToggle.addEventListener('change', (e) => {
      if (projectState.heading) projectState.heading.enabled = e.target.checked;
      saveProjectState(`Heading Toggle: ${e.target.checked}`);
    });
  }

  if (headingTitleInput) {
    headingTitleInput.addEventListener('change', (e) => {
      if (projectState.heading) projectState.heading.title = e.target.value;
      saveProjectState(`Heading Title: ${e.target.value}`);
    });
  }

  if (headingSubtitleInput) {
    headingSubtitleInput.addEventListener('change', (e) => {
      if (projectState.heading) projectState.heading.subtitle = e.target.value;
      saveProjectState(`Heading Subtitle: ${e.target.value}`);
    });
  }

  if (bgmFadeInInput) {
    bgmFadeInInput.addEventListener('change', (e) => {
      if (blockLegacyAudioEdit()) return;
      const val = parseFloat(e.target.value);
      if (!Number.isFinite(val)) return;
      if (projectState.audio) projectState.audio.fade_in = val;
      saveProjectState(`BGM Fade-In: ${val}s`);
    });
  }

  if (bgmFadeOutInput) {
    bgmFadeOutInput.addEventListener('change', (e) => {
      if (blockLegacyAudioEdit()) return;
      const val = parseFloat(e.target.value);
      if (!Number.isFinite(val)) return;
      if (projectState.audio) projectState.audio.fade_out = val;
      saveProjectState(`BGM Fade-Out: ${val}s`);
    });
  }

  if (btnExportVideo) btnExportVideo.addEventListener('click', triggerExportFlow);
  if (btnHeaderExport) btnHeaderExport.addEventListener('click', triggerExportFlow);

  // Keep monitoring attached to the admitted identity, including after reopen.
  const terminalJobStates = new Set(['completed', 'failed', 'cancelled', 'interrupted', 'recovery_required']);
  function storedJobId(kind) {
    try { return localStorage.getItem(`neptune-${kind}-job`) || null; } catch (_) { return null; }
  }
  function rememberJobId(kind, id) {
    try { localStorage.setItem(`neptune-${kind}-job`, id); } catch (_) { /* Monitoring also works without browser storage. */ }
  }
  async function jobRequest(url, options = {}) {
    const response = await revisionFetch(url, options);
    const value = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(value.message || value.detail || `HTTP ${response.status}`);
    return value;
  }
  function jobMessage(job) {
    const label = {queued: 'Queued', running: 'Running', cancel_requested: 'Cancellation requested',
      completed: 'Completed', failed: 'Failed', cancelled: 'Cancelled', interrupted: 'Interrupted',
      recovery_required: 'Recovery required'}[job.status] || String(job.status || 'Status unavailable');
    return `${label}${job.message ? ` · ${job.message}` : ''}`;
  }
  let exportPollTimer = null, exportPollGeneration = 0;
  let exportJobId = storedJobId('export'), exportJobState = null, exportStarting = false, exportCancelling = false;
  const btnCancelExport = document.getElementById('btnCancelExport');
  const btnDownloadExported = document.getElementById('btnDownloadExported');
  function renderExportJob(job) {
    exportJobState = job;
    const progress = Math.max(0, Math.min(100, Number(job.progress) || 0));
    exportProgressPct.textContent = job.status === 'completed' ? '100% ✓' : `${progress}%`;
    exportProgressBar.style.width = `${progress}%`;
    exportStatusMessage.textContent = jobMessage(job);
    window.NeptunePerformance?.render(document.getElementById('exportPerformanceDetails'), job.metadata?.performance || job.metadata?.performance_live);
    exportActionsRow.style.display = 'flex';
    btnCancelExport.hidden = terminalJobStates.has(job.status);
    btnCancelExport.disabled = exportCancelling || job.status === 'cancel_requested';
    btnDownloadExported.hidden = job.status !== 'completed' || !job.output_file;
    if (!btnDownloadExported.hidden) btnDownloadExported.href = `/api/jobs/${encodeURIComponent(exportJobId)}/output`;
    else btnDownloadExported.removeAttribute('href');
  }
  function stopExportPolling() {
    clearTimeout(exportPollTimer); exportPollTimer = null; exportPollGeneration++;
  }

  async function triggerExportFlow() {
    exportModal.classList.add('open');
    if (exportStarting) return;
    if (exportJobState?.status === 'recovery_required') {
      renderExportJob(exportJobState);
      return;
    }
    exportStarting = true;
    exportActionsRow.style.display = 'flex';
    btnDownloadExported.hidden = true;
    btnCancelExport.hidden = true;
    if (exportJobId && !terminalJobStates.has(exportJobState?.status)) {
      try {
        const job = await jobRequest(`/api/jobs/${encodeURIComponent(exportJobId)}`);
        if (job.job_id !== exportJobId) throw Error('Export status returned a different job identity.');
        renderExportJob(job);
        if (job.status === 'recovery_required') { exportStarting = false; return; }
        if (!terminalJobStates.has(job.status)) { pollExportProgress(); exportStarting = false; return; }
      } catch (err) {
        exportStatusMessage.textContent = `Export status unavailable: ${err.message}. The retained job has not been confirmed stopped.`;
        exportStarting = false;
        return;
      }
    }
    stopExportPolling();
    exportProgressPct.textContent = '0%';
    exportProgressBar.style.width = '0%';
    exportStatusMessage.textContent = 'Verifying and saving project state...';
    window.NeptunePerformance?.render(document.getElementById('exportPerformanceDetails'), null);

    // Flush any pending save before export
    try {
      if (typeof flushPendingSave === 'function') {
        await flushPendingSave();
      }
    } catch (saveErr) {
      exportStatusMessage.textContent = `Cannot export: Save failed (${saveErr.message}).`;
      exportStarting = false;
      alert(`Cannot export: Failed to save project state (${saveErr.message}). Please resolve save errors before exporting.`);
      return;
    }

    if (typeof isDirty !== 'undefined' && isDirty) {
      exportStatusMessage.textContent = 'Cannot export: Unsaved changes pending.';
      exportStarting = false;
      alert('Cannot export: Project has unsaved edits.');
      return;
    }

    exportStatusMessage.textContent = 'Initializing broadcast video compositor...';

    try {
      const result = await jobRequest('/api/export', { method: 'POST' });
      if (typeof result.job_id !== 'string' || !result.job_id) throw Error('Export did not return a job identity. Inspect Jobs before retrying.');
      exportJobId = result.job_id; rememberJobId('export', exportJobId);
      if (result.job?.job_id === exportJobId) renderExportJob(result.job);
      else exportStatusMessage.textContent = 'Job admitted. Checking worker status…';
      pollExportProgress();
    } catch (err) {
      exportStatusMessage.textContent = `Error: ${err.message}`;
    } finally { exportStarting = false; }
  }

  btnCloseExportModal.addEventListener('click', () => {
    exportModal.classList.remove('open');
    stopExportPolling();
  });

  btnCancelExport.addEventListener('click', async () => {
    if (!exportJobId || exportCancelling || terminalJobStates.has(exportJobState?.status)) return;
    const id = exportJobId;
    exportCancelling = true; btnCancelExport.disabled = true;
    try {
      await jobRequest(`/api/jobs/${encodeURIComponent(id)}/cancel`, {method: 'POST'});
      if (id === exportJobId) pollExportProgress();
    } catch (err) { exportStatusMessage.textContent = `Cancellation could not be confirmed: ${err.message}`; }
    finally { exportCancelling = false; btnCancelExport.disabled = exportJobState?.status === 'cancel_requested'; }
  });

  function pollExportProgress() {
    stopExportPolling();
    const token = exportPollGeneration, id = exportJobId;
    async function poll() {
      if (!id || id !== exportJobId || token !== exportPollGeneration || !exportModal.classList.contains('open')) return;
      try {
        const job = await jobRequest(`/api/jobs/${encodeURIComponent(id)}`);
        if (id !== exportJobId || token !== exportPollGeneration) return;
        if (job.job_id !== id) throw Error('Export status returned a different job identity.');
        renderExportJob(job);
        if (terminalJobStates.has(job.status)) return;
      } catch (err) {
        if (id !== exportJobId || token !== exportPollGeneration) return;
        exportStatusMessage.textContent = `Export status unavailable: ${err.message}. Monitoring the same job.`;
      }
      if (token === exportPollGeneration && exportModal.classList.contains('open')) exportPollTimer = setTimeout(poll, 1500);
    }
    poll();
  }

  // -------------------------------------------------------------
  // 9. Editable Transcript List
  // -------------------------------------------------------------
  function renderTranscriptList() {
    transcriptList.innerHTML = '';
    if (!projectState?.subtitles) return;

    if (phraseCountBadge) {
      phraseCountBadge.textContent = `${projectState.subtitles.length}`;
    }

    projectState.subtitles.forEach(sub => {
      const card = document.createElement('div');
      card.className = 'transcript-card';
      card.id = `sub-card-${sub.id}`;

      card.innerHTML = `
        <div class="card-time-row">
          <span>${formatTime(sub.start)} - ${formatTime(sub.end)}</span>
          <button class="btn-sm btn-seek" style="background: none; border: none; color: var(--accent-cyan); cursor: pointer;">▶ Play</button>
        </div>
        <input type="text" class="transcript-text-input" value="${escapeHtml(sub.text)}" />
      `;

      card.querySelector('.btn-seek').addEventListener('click', () => {
        seekTimelineTime(sub.start);
        playTimeline();
      });

      card.querySelector('.transcript-text-input').addEventListener('change', (e) => {
        if(sub.words?.length){e.target.value=sub.text;return;}
        sub.text = e.target.value;
        saveProjectState(`Edited text: "${sub.text.substring(0, 15)}..."`);
      });

      if(sub.words?.length){
        const input=card.querySelector('.transcript-text-input');input.readOnly=true;
        const canonical=projectState.canonical_timeline;
        const row=canonical && window.NeptuneCanonicalView?.objects(projectState).find(item=>item.ref.kind==='item' && item.type==='caption' && item.ref.id===sub.id);
        const note=document.createElement('p');note.textContent=row?'Correct timed words in the selected caption inspector.':'Timed words are retained. Word correction requires canonical caption adoption and alignment.';card.append(note);
        if(row){
          const select=document.createElement('button');select.type='button';select.className='btn-subtle-outline';select.textContent='Select caption';select.dataset.captionId=row.ref.id;
          select.addEventListener('click',()=>{
            selectionFromContext=false;selectedCanonicalObject={...row.ref};selectedTimelineItemId=null;
            pauseTimeline();seekTimelineTime(row.start/1e6);renderCanonicalProject();markCanvasDirty();
            document.getElementById('canonicalObjectInspector').scrollIntoView?.({block:'nearest'});
          });card.append(select);
        }
      }

      transcriptList.appendChild(card);
    });
  }

  // -------------------------------------------------------------
  // 10. Multi-Track Interactive Timeline
  // -------------------------------------------------------------
  function renderTimeline() {
    const duration = Math.max(.001, getTimelineDuration() || 0);

    timelineRuler.innerHTML = '';
    for (let s = 0; s <= Math.ceil(duration); s += 15) {
      const mark = document.createElement('div');
      mark.className = 'ruler-tick-item ruler-mark';
      mark.style.left = `${(s / duration) * 100}%`;
      mark.textContent = `${s}s`;
      timelineRuler.appendChild(mark);
    }

    if(projectState?.canonical_timeline && window.NeptuneCanonicalView){renderCanonicalProject();return;}

    trackVisualsContent.innerHTML = '';
    const canonical = projectState.canonical_timeline;
    const videoItems = (canonical?.tracks || []).filter(track => track.kind === 'video')
      .flatMap(track => (track.items || []).map(item => ({ item, locked: track.locked || item.locked })));
    if (selectedTimelineItemId && !videoItems.some(({ item }) => item.item_id === selectedTimelineItemId)) selectedTimelineItemId = null;
    videoItems.forEach(({ item, locked }) => {
      const asset = canonical.media?.[item.media_id] || {};
      const label = String(asset.original_name || asset.resolver_uri || item.item_id).split(/[\/\\]/).pop()
        .replace(/_[a-f0-9]{32}(?=\.[^.]+$)/i, '');
      const start = item.timeline_start_us / 1e6, end = item.timeline_end_us / 1e6;
      const block = document.createElement('div');
      block.className = 'timeline-block visual-block source-clip-block';
      block.classList.toggle('selected-source-clip', item.item_id === selectedTimelineItemId);
      block.classList.toggle('locked-source-clip', !!locked);
      block.dataset.itemId = item.item_id;
      block.dataset.mediaId = item.media_id;
      block.dataset.timelineStartUs = item.timeline_start_us;
      block.dataset.timelineEndUs = item.timeline_end_us;
      block.style.left = `${(start / duration) * 100}%`;
      block.style.width = `${((end - start) / duration) * 100}%`;
      block.textContent = `${locked ? '🔒 ' : ''}${label}`;
      block.title = `${label}\nTimeline ${start.toFixed(3)}–${end.toFixed(3)}s\nSource ${(item.source_in_us / 1e6).toFixed(3)}–${(item.source_out_us / 1e6).toFixed(3)}s\n${item.item_id}`;
      block.setAttribute('role', 'button');
      block.tabIndex = 0;
      block.setAttribute('aria-label', `Select ${label}; timeline ${start.toFixed(2)} to ${end.toFixed(2)} seconds`);
      block.setAttribute('aria-pressed', String(item.item_id === selectedTimelineItemId));
      const select = (fraction) => {
        pauseTimeline();
        selectedTimelineItemId = item.item_id;
        const frameDuration = canonical.fps_den / canonical.fps_num;
        seekTimelineTime(Math.min(end - Math.min(frameDuration, (end - start) / 2), start + fraction * (end - start)));
        renderTimeline();
        markCanvasDirty();
      };
      block.addEventListener('click', event => {
        event.stopPropagation();
        const bounds = block.getBoundingClientRect();
        select(Math.max(0, Math.min(1, (event.clientX - bounds.left) / Math.max(1, bounds.width))));
        if (activeEditingTool === 'razor') splitSelectedVideo();
      });
      block.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); event.stopPropagation(); select(.5); }
      });
      trackVisualsContent.appendChild(block);
    });
    projectState.overlays?.forEach(ov => {
      const block = document.createElement('div');
      block.className = 'timeline-block visual-block';
      block.style.left = `${(ov.start / duration) * 100}%`;
      block.style.width = `${Math.max(1.2, ((ov.end - ov.start) / duration) * 100)}%`;
      block.textContent = ov.name;
      block.title = `${ov.name} (${ov.start}s - ${ov.end}s)`;

      block.addEventListener('click', (e) => {
        e.stopPropagation();
        selectedTimelineItemId = null;
        seekTimelineTime(ov.start);
        playTimeline();
      });

      trackVisualsContent.appendChild(block);
    });

    trackSubtitlesContent.innerHTML = '';
    projectState.subtitles?.forEach(sub => {
      const block = document.createElement('div');
      block.className = 'timeline-block subtitle-block';
      block.style.left = `${(sub.start / duration) * 100}%`;
      block.style.width = `${Math.max(1.2, ((sub.end - sub.start) / duration) * 100)}%`;
      block.textContent = sub.text;
      block.title = `"${sub.text}" (${sub.start}s - ${sub.end}s)`;

      block.addEventListener('click', (e) => {
        e.stopPropagation();
        selectedTimelineItemId = null;
        seekTimelineTime(sub.start);
        playTimeline();
      });

      trackSubtitlesContent.appendChild(block);
    });
  }

  timelineTracksWrapper.addEventListener('click', (e) => {
    const rect = timelineTracksWrapper.getBoundingClientRect();
    const clickX = e.clientX - rect.left;
    const totalW = rect.width;
    if (clickX >= 0 && totalW > 0) {
      const pct = Math.max(0, Math.min(1, clickX / totalW));
      const dur = getTimelineDuration() || 0;
      seekTimelineTime(pct * dur);
      markCanvasDirty();
    }
  });

  // -------------------------------------------------------------
  // 11. Playback Handlers
  // -------------------------------------------------------------
  btnPlayPause.addEventListener('click', togglePlayPause);
  videoPlayer.addEventListener('click', togglePlayPause);

  function togglePlayPause() {
    markCanvasDirty();
    if (!isTimelinePlaying()) {
      playTimeline().catch(() => {});
      if (bgmAudio && !usesMasterAudio() && !timelinePreview?.usesRenderedAudio?.()) {
        bgmAudio.currentTime = getTimelineTime() % (bgmAudio.duration || 92.0);
        bgmAudio.play().catch(() => {});
      }
      if (playPauseIcon) {
        playPauseIcon.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="4" width="4" height="16"></rect><rect x="14" y="4" width="4" height="16"></rect></svg>';
      }
    } else {
      pauseTimeline();
      if (bgmAudio) bgmAudio.pause();
      if (playPauseIcon) {
        playPauseIcon.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>';
      }
    }
  }

  videoPlayer.addEventListener('seeked', () => {
    if (bgmAudio) bgmAudio.currentTime = getTimelineTime() % (bgmAudio.duration || 92.0);
    markCanvasDirty();
  });
  videoPlayer.addEventListener('seeking', markCanvasDirty);
  videoPlayer.addEventListener('timeupdate', markCanvasDirty);
  videoPlayer.addEventListener('play', () => {
    markCanvasDirty();
    if ('requestVideoFrameCallback' in HTMLVideoElement.prototype) {
      const onVfc = () => {
        markCanvasDirty();
        if (isTimelinePlaying()) {
          videoPlayer.requestVideoFrameCallback(onVfc);
        }
      };
      videoPlayer.requestVideoFrameCallback(onVfc);
    }
  });
  videoPlayer.addEventListener('pause', markCanvasDirty);

  if (btnToStart) {
    btnToStart.addEventListener('click', () => {
      seekTimelineTime(0);
      if (bgmAudio) bgmAudio.currentTime = 0;
    });
  }

  if (btnStepBack) {
    btnStepBack.addEventListener('click', () => {
      seekTimelineTime(Math.max(0, getTimelineTime() - 1/30));
    });
  }

  if (btnStepForward) {
    btnStepForward.addEventListener('click', () => {
      seekTimelineTime(Math.min(getTimelineDuration(), getTimelineTime() + 1/30));
    });
  }

  if (btnToEnd) {
    btnToEnd.addEventListener('click', () => {
      const dur = getTimelineDuration() || 0;
      seekTimelineTime(Math.max(0, dur - 0.05));
    });
  }

  if (btnLoop) {
    btnLoop.addEventListener('click', () => {
      videoPlayer.loop = !videoPlayer.loop;
      btnLoop.classList.toggle('active', videoPlayer.loop);
    });
  }

  if (btnMuteToggle) {
    btnMuteToggle.addEventListener('click', () => {
      voiceMonitor().muted = !voiceMonitor().muted;
      if (bgmAudio) bgmAudio.muted = voiceMonitor().muted;
      btnMuteToggle.innerHTML = voiceMonitor().muted
        ? '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><line x1="23" y1="9" x2="17" y2="15"></line><line x1="17" y1="9" x2="23" y2="15"></line></svg>'
        : '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><path d="M19.07 4.93a10 10 0 0 1 0 14.14M15.54 8.46a5 5 0 0 1 0 7.07"></path></svg>';
    });
  }

  for(const id of ['btnMuteToggle','btnMuteA1','btnMuteA2','btnSoloA1','btnSoloA2'])document.getElementById(id)?.addEventListener('click',()=>timelinePreview?.refreshPlaybackAudio?.());

  btnToggleSafeArea.addEventListener('click', () => {
    safeAreaGuide.classList.toggle('active');
    btnToggleSafeArea.classList.toggle('active');
  });

  function isTypingContext(e) {
    const el = document.activeElement;
    if (!el) return false;
    const tag = el.tagName.toLowerCase();
    return tag === 'input' || tag === 'textarea' || tag === 'select' || el.isContentEditable;
  }

  document.addEventListener('keydown', (e) => {
    const ctrlOrCmd = e.ctrlKey || e.metaKey;
    const isTyping = isTypingContext(e);

    // Escape closes all menus, modals, drawers regardless of focus
    if (e.key === 'Escape') {
      if (typeof closeAllModals === 'function') closeAllModals();
      if (document.activeElement && isTyping) {
        document.activeElement.blur();
      }
      return;
    }

    // Hotkeys active even when focused in an input
    if (ctrlOrCmd && e.key.toLowerCase() === 's') {
      e.preventDefault();
      manualSave('Project Saved (Ctrl+S)');
      return;
    }
    if (ctrlOrCmd && e.key.toLowerCase() === 'z' && !e.shiftKey) {
      e.preventDefault();
      handleUndo();
      return;
    }
    if ((ctrlOrCmd && e.key.toLowerCase() === 'y') || (ctrlOrCmd && e.shiftKey && e.key.toLowerCase() === 'z')) {
      e.preventDefault();
      handleRedo();
      return;
    }

    // Prevent trigger of single-key shortcuts while typing in inputs
    if (isTyping) return;

    // Workspace switches (Alt + 1, 2, 3, S)
    if (e.altKey && e.key === '1') {
      e.preventDefault();
      switchStep(1);
      if (typeof showToast === 'function') showToast('Workspace: Subtitles', '📑');
      return;
    }
    if (e.altKey && e.key === '2') {
      e.preventDefault();
      switchStep(3);
      if (typeof showToast === 'function') showToast('Workspace: B-Roll Media', '🎞');
      return;
    }
    if (e.altKey && e.key === '3') {
      e.preventDefault();
      switchStep(4);
      if (typeof showToast === 'function') showToast('Workspace: Audio Mix', '🎚');
      return;
    }
    if (e.altKey && e.key.toLowerCase() === 's') {
      e.preventDefault();
      if (btnToggleSafeArea) btnToggleSafeArea.click();
      if (typeof showToast === 'function') showToast('9:16 Safe Margins toggled', '📐');
      return;
    }

    // Ctrl / Cmd Shortcuts
    if (ctrlOrCmd && e.key.toLowerCase() === 'n') {
      e.preventDefault();
      if (typeof triggerNewProject === 'function') triggerNewProject();
      return;
    }
    if (ctrlOrCmd && e.key.toLowerCase() === 'i') {
      e.preventDefault();
      const mediaInput = document.getElementById('mediaFileInput');
      if (mediaInput) mediaInput.click();
      return;
    }
    if (ctrlOrCmd && e.key.toLowerCase() === 'e') {
      e.preventDefault();
      switchStep(4);
      if (typeof showToast === 'function') showToast('Render & Export MP4 Pipeline', '🎬');
      return;
    }
    if (ctrlOrCmd && e.key.toLowerCase() === 'b') {
      e.preventDefault();
      if (btnToggleBold) btnToggleBold.click();
      if (typeof showToast === 'function') showToast('Subtitle Bold toggled', '𝗕');
      return;
    }
    if (ctrlOrCmd && e.key.toLowerCase() === 'h') {
      e.preventDefault();
      if (historyDrawer) historyDrawer.classList.toggle('open');
      if (typeof showToast === 'function') showToast('Edit history drawer toggled', '📜');
      return;
    }
    if (ctrlOrCmd && e.key.toLowerCase() === 'l') {
      e.preventDefault();
      if (btnLoop) btnLoop.click();
      if (typeof showToast === 'function') showToast(`Loop Playback: ${videoPlayer.loop ? 'ON' : 'OFF'}`, '🔁');
      return;
    }

    // Single-key NLE Transport & Edit Shortcuts
    if (e.code === 'Space') {
      e.preventDefault();
      togglePlayPause();
      return;
    }
    if (e.key === 'Home') {
      e.preventDefault();
      if (btnToStart) btnToStart.click();
      if (typeof showToast === 'function') showToast('Jumped to Sequence Start', '⏮');
      return;
    }
    if (e.key === 'End') {
      e.preventDefault();
      if (btnToEnd) btnToEnd.click();
      if (typeof showToast === 'function') showToast('Jumped to Sequence End', '⏭');
      return;
    }
    if (e.key === 'ArrowLeft' || e.key.toLowerCase() === 'j') {
      e.preventDefault();
      if (btnStepBack) btnStepBack.click();
      if (typeof showToast === 'function') showToast('Step 1 Frame Back', '◀');
      return;
    }
    if (e.key === 'ArrowRight' || e.key.toLowerCase() === 'l') {
      e.preventDefault();
      if (btnStepForward) btnStepForward.click();
      if (typeof showToast === 'function') showToast('Step 1 Frame Forward', '▶');
      return;
    }
    if (e.key.toLowerCase() === 'c') {
      e.preventDefault();
      if (btnRazorSplit) btnRazorSplit.click();
      return;
    }
    if (e.key === 'Delete' || e.key === 'Backspace') {
      e.preventDefault();
      if (btnRippleDelete) btnRippleDelete.click();
      return;
    }
    if (e.key.toLowerCase() === 'v') {
      e.preventDefault();
      setEditingTool('select');
      if (typeof showToast === 'function') showToast('Selection Tool (Pointer)', '↖');
      return;
    }
    if (e.key.toLowerCase() === 'b') {
      e.preventDefault();
      switchStep(3);
      if (btnOpenVisualAdder) btnOpenVisualAdder.click();
      if (typeof showToast === 'function') showToast('Insert B-Roll Media', '🎞');
      return;
    }
    if (e.key.toLowerCase() === 's' && !e.altKey && !ctrlOrCmd) {
      e.preventDefault();
      if (btnSnapToggle) btnSnapToggle.click();
      if (typeof showToast === 'function') showToast(`Magnetic Snapping: ${isSnappingEnabled ? 'ON' : 'OFF'}`, '🧲');
      return;
    }
    if (e.key.toLowerCase() === 'z' && e.shiftKey && !ctrlOrCmd) {
      e.preventDefault();
      setTimelineZoom(1.0);
      if (typeof showToast === 'function') showToast('Fit Sequence to Screen (100%)', '⤢');
      return;
    }
    if (e.key === '+' || e.key === '=') {
      e.preventDefault();
      setTimelineZoom(timelineZoom + 0.25);
      if (typeof showToast === 'function') showToast(`Timeline Zoom: ${Math.round(timelineZoom * 100)}%`, '🔍');
      return;
    }
    if (e.key === '-' || e.key === '_') {
      e.preventDefault();
      setTimelineZoom(timelineZoom - 0.25);
      if (typeof showToast === 'function') showToast(`Timeline Zoom: ${Math.round(timelineZoom * 100)}%`, '🔍');
      return;
    }
    if (e.key === '0' && !ctrlOrCmd) {
      e.preventDefault();
      setTimelineZoom(1.0);
      if (typeof showToast === 'function') showToast('Timeline Zoom: 100%', '🔍');
      return;
    }
    if (e.key.toLowerCase() === 'f' && !ctrlOrCmd) {
      e.preventDefault();
      if (typeof toggleFullscreen === 'function') toggleFullscreen();
      if (typeof showToast === 'function') showToast('Fullscreen Monitor Toggled', '🖥');
      return;
    }
    if (e.key.toLowerCase() === 'm' && !ctrlOrCmd) {
      e.preventDefault();
      if (btnMuteToggle) btnMuteToggle.click();
      if (typeof showToast === 'function') showToast(`Master Audio: ${videoPlayer.muted ? 'MUTED' : 'ACTIVE'}`, '🔇');
      return;
    }
    if (e.key === '?' || (e.shiftKey && e.key === '/')) {
      e.preventDefault();
      const modal = document.getElementById('shortcutsModal');
      if (modal) {
        modal.classList.add('open');
        modal.style.display = 'flex';
      }
      if (typeof showToast === 'function') showToast('Keyboard Shortcuts Reference', '⌨️');
      return;
    }
  });

  // -------------------------------------------------------------
  // 12. State Persistence & Save Controller (Revision Safe)
  // -------------------------------------------------------------
  const saveStatusIndicator = document.getElementById('saveStatusIndicator');
  let saveTimeout = null;
  let inFlightSavePromise = null;
  let retrySavePromise = null;
  let historyNavigationPromise = null;
  let queuedSave = null;
  let saveWaiters = [];
  let localEditGeneration = 0;
  let savedEditGeneration = 0;
  let isDirty = false;
  let lastSavedRevision = 1;
  let saveBlockedReason = null;
  let unresolvedAttempt = null;

  function updateSaveIndicator(status, message, detail = '') {
    if (!saveStatusIndicator) return;
    const appearance = ['conflict', 'recovery'].includes(status) ? 'error' : status;
    saveStatusIndicator.className = `save-status-indicator ${appearance}`;
    saveStatusIndicator.dataset.status = status;
    saveStatusIndicator.textContent = message;
    saveStatusIndicator.title = detail || (status === 'conflict'
      ? 'Local edits are kept. Review the newer server state before using Revert.'
      : 'Project Save Status (Click to save / retry)');
  }

  function saveError(message, saveStatus = 'error', uncertain = false) {
    return Object.assign(new Error(message), { saveStatus, uncertain });
  }

  function operationId() {
    return window.crypto.randomUUID();
  }

  async function readPersistenceStatus() {
    const response = await window.fetch('/api/project/persistence', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok || !['saved', 'recovery_required'].includes(data.status)) {
      throw saveError(data.message || `Project status HTTP ${response.status}`, data.code === 'recovery_required' ? 'recovery' : 'error');
    }
    return data;
  }

  function acceptCommittedState(state, generation) {
    lastSavedRevision = state.revision;
    savedEditGeneration = Math.max(savedEditGeneration, generation);
    if (generation === localEditGeneration) {
      projectState = state;
      window.__projectState = projectState;
      isDirty = false;
      preloadVisualAssets();
      syncUIFromState();
      renderTimeline();
    } else {
      // Only our confirmed save can move the base of the remaining local edits.
      projectState.revision = state.revision;
      if (projectState.canonical_timeline) projectState.canonical_timeline.project_revision = state.revision;
      isDirty = true;
    }
  }

  async function reconcileAttempt(attempt, { definiteNoncommit = false, allowRetry = false } = {}) {
    let persistence;
    try { persistence = await readPersistenceStatus(); }
    catch (error) { throw saveError(`Save outcome unconfirmed: ${error.message}`, error.saveStatus || 'error', true); }
    const receipt = (persistence.receipts || []).find(entry => entry.operation_id === attempt.operationId);
    const revision = persistence.committed_revision;
    if (receipt && receipt.revision === revision && persistence.state?.revision === revision) {
      if (attempt.kind !== 'save' && attempt.generation !== localEditGeneration) {
        throw saveError('History changed on the server while local edits were made. Local edits are kept.', 'conflict');
      }
      acceptCommittedState(persistence.state, attempt.generation);
      unresolvedAttempt = null;
      if (persistence.status === 'recovery_required') {
        throw saveError(persistence.message || 'The project committed, but storage recovery is required.', 'recovery');
      }
      return { success: true, state: persistence.state, reconciled: true };
    }
    if (persistence.status === 'recovery_required' && (!persistence.state || revision == null)) {
      throw saveError(persistence.message || 'Storage recovery is required; no authoritative revision is available.', 'recovery');
    }
    if (revision !== attempt.expectedRevision) {
      throw saveError('A newer project revision is on the server. Local edits are kept.', 'conflict');
    }
    if (persistence.status === 'recovery_required') {
      throw saveError(persistence.message || 'Storage recovery is required.', 'recovery');
    }
    if (definiteNoncommit) {
      unresolvedAttempt = null;
      return null;
    }
    // A GET can overtake a delayed POST. No receipt at the old revision does not
    // prove that the original request will never commit. A manual retry still
    // uses that same CAS base, so at most one racing request can publish.
    if (allowRetry) return null;
    throw saveError('Save outcome is unconfirmed; local edits are kept. Retry will check the server before saving.', 'error', true);
  }

  async function requestCommittedMutation(url, body, attempt) {
    unresolvedAttempt = attempt;
    let reconciliationTried = false;
    try {
      const headers = { 'X-Neptune-Revision': String(attempt.expectedRevision), 'X-Neptune-Operation': attempt.operationId };
      if (body) headers['Content-Type'] = 'application/json';
      const response = await revisionFetch(url, { method: 'POST', headers, ...(body ? { body: JSON.stringify(body) } : {}) });
      const data = await response.json();
      if (!response.ok) {
        let status = response.status === 409 ? 'conflict' : data.code === 'recovery_required' || data.committed ? 'recovery' : 'error';
        if (response.status >= 500 || data.committed) {
          reconciliationTried = true;
          const confirmed = await reconcileAttempt(attempt, { definiteNoncommit: data.committed === false });
          if (confirmed) return confirmed;
          // A baseline repair can complete during this GET while the requested
          // edit remains uncommitted. The operation failed; recovery is settled.
          if (data.committed === false) status = 'error';
        } else {
          unresolvedAttempt = null;
        }
        throw saveError(data.message || `Server returned HTTP ${response.status}`, status);
      }
      if (!data.state?.revision || data.success === false) {
        if (data.success === false) {
          unresolvedAttempt = null;
          throw saveError(data.message || 'History operation was not applied');
        }
        throw saveError('Server response did not confirm the committed project', 'error', true);
      }
      unresolvedAttempt = null;
      return { ...data, success: true };
    } catch (error) {
      // A missing HTTP/JSON response is not proof that the durable write failed.
      if (unresolvedAttempt && !reconciliationTried && (!error.saveStatus || error.uncertain)) {
        const confirmed = await reconcileAttempt(attempt);
        if (confirmed) return confirmed;
        throw saveError(error.message || 'Save request failed');
      }
      throw error;
    }
  }

  function reportSaveFailure(error) {
    saveBlockedReason = error.saveStatus || 'error';
    isDirty = localEditGeneration !== savedEditGeneration;
    const labels = { conflict: 'Revision conflict', recovery: 'Recovery required', error: error.uncertain ? 'Save outcome unconfirmed' : 'Save failed (Retry)' };
    updateSaveIndicator(saveBlockedReason, labels[saveBlockedReason], error.message);
    console.error('Project persistence:', error);
    return { success: false, error };
  }

  function settleSaveWaiters(result) {
    const waiters = saveWaiters;
    saveWaiters = [];
    waiters.forEach(resolve => resolve(result));
  }

  async function _executeSave(description, snapshot, generation) {
    updateSaveIndicator('saving', 'Saving…');
    const attempt = { kind: 'save', operationId: operationId(), expectedRevision: snapshot.revision || lastSavedRevision, generation };
    const data = await requestCommittedMutation('/api/project', {
      description, state: snapshot, expected_revision: attempt.expectedRevision, operation_id: attempt.operationId
    }, attempt);
    acceptCommittedState(data.state, generation);
    await fetchHistory();
    return data;
  }

  function queueOrExecuteSave(description) {
    queuedSave = { description };
    if(typeof canonicalEditOperation!=='undefined' && canonicalEditOperation)return canonicalEditOperation.then(result=>result.success?queueOrExecuteSave(description):result);
    if (inFlightSavePromise || historyNavigationPromise) return inFlightSavePromise || historyNavigationPromise;
    if (saveBlockedReason) return Promise.resolve({ success: false, error: saveError('Resolve the save status before retrying', saveBlockedReason) });
    inFlightSavePromise = (async () => {
      let result = { success: true };
      try {
        while (queuedSave) {
          const next = queuedSave;
          queuedSave = null;
          const generation = localEditGeneration;
          const snapshot = JSON.parse(JSON.stringify(projectState));
          result = await _executeSave(next.description, snapshot, generation);
        }
        updateSaveIndicator(isDirty ? 'dirty' : 'saved', isDirty ? 'Unsaved changes' : 'Saved');
      } catch (error) {
        queuedSave = null;
        result = reportSaveFailure(error);
      } finally {
        inFlightSavePromise = null;
        settleSaveWaiters(result);
      }
      return result;
    })();
    return inFlightSavePromise;
  }

  function saveProjectState(description = 'User Edit', immediate = false) {
    if (!projectState) return Promise.resolve({ success: false, error: saveError('No project is loaded') });
    markCanvasDirty();
    localEditGeneration++;
    isDirty = true;
    if (!saveBlockedReason) updateSaveIndicator('dirty', 'Unsaved changes');
    if (saveTimeout) { clearTimeout(saveTimeout); saveTimeout = null; }
    if (saveBlockedReason && !immediate) {
      return Promise.resolve({ success: false, error: saveError('Local edits kept; resolve the save status before retrying', saveBlockedReason) });
    }
    const completion = new Promise(resolve => saveWaiters.push(resolve));
    if (saveBlockedReason) {
      retryPendingSave(description);
    } else if (immediate || inFlightSavePromise || historyNavigationPromise) {
      queueOrExecuteSave(description);
    } else {
      saveTimeout = setTimeout(() => {
        saveTimeout = null;
        queueOrExecuteSave(description);
      }, 350);
    }
    return completion;
  }

  function retryPendingSave(description) {
    if (retrySavePromise) return retrySavePromise;
    if (inFlightSavePromise || historyNavigationPromise) return inFlightSavePromise || historyNavigationPromise;
    retrySavePromise = (async () => {
      try {
        if (unresolvedAttempt) {
          const confirmed = await reconcileAttempt(unresolvedAttempt, { allowRetry: true });
          if (confirmed && !isDirty) {
            saveBlockedReason = null;
            updateSaveIndicator('saved', 'Saved');
            await fetchHistory();
            settleSaveWaiters(confirmed);
            return;
          }
        }
        const persistence = await readPersistenceStatus();
        if (persistence.status === 'recovery_required') throw saveError(persistence.message || 'Storage recovery is required.', 'recovery');
        if (persistence.committed_revision !== projectState.revision) throw saveError('A newer project revision is on the server. Local edits are kept.', 'conflict');
        saveBlockedReason = null;
        queueOrExecuteSave(description);
      } catch (error) {
        queuedSave = null;
        settleSaveWaiters(reportSaveFailure(error));
      } finally { retrySavePromise = null; }
    })();
    return retrySavePromise;
  }

  async function flushPendingSave() {
    const objectOperation=typeof canonicalEditOperation!=='undefined'?canonicalEditOperation:null;
    if(objectOperation){const result=await objectOperation;if(!result.success)throw result.error || saveError('Object edit was not saved');}
    if (saveTimeout) { clearTimeout(saveTimeout); saveTimeout = null; queuedSave = { description: 'Pre-action Save' }; }
    if (saveBlockedReason) throw saveError('Resolve the project save status before continuing', saveBlockedReason);
    if (queuedSave && !inFlightSavePromise && !historyNavigationPromise) queueOrExecuteSave(queuedSave.description);
    if (inFlightSavePromise) {
      const result = await inFlightSavePromise;
      if (!result.success) throw result.error;
    }
    if (isDirty) throw saveError('Unsaved changes remain');
  }

  function cancelPendingDebouncedSave() {
    if (saveTimeout) { clearTimeout(saveTimeout); saveTimeout = null; }
    queuedSave = null;
    // Explicit Revert may discard local edits; other callers retain dirty state.
    if (!inFlightSavePromise) settleSaveWaiters({ success: false, cancelled: true });
  }

  async function manualSave(description) {
    let result;
    if (!projectState) {
      result = { success: false, error: saveError('No committed project is available; resolve the project status before saving.', saveBlockedReason || 'error') };
    } else {
      // Save requests do not invent a new content edit. Wait for history first,
      // then capture its confirmed state; input callbacks register generations.
      if (historyNavigationPromise) {
        result = await historyNavigationPromise;
        if (!result.success) {
          showToast(result.error?.message || 'History operation was not saved', '⚠️', 5000);
          return result;
        }
      }
      if (saveTimeout) { clearTimeout(saveTimeout); saveTimeout = null; }
      const completion = new Promise(resolve => saveWaiters.push(resolve));
      if (saveBlockedReason) retryPendingSave(description);
      else queueOrExecuteSave(description);
      result = await completion;
    }
    if (result.success && !isDirty && !saveBlockedReason) showToast('Project state saved', '💾');
    else if (!result.success) showToast(result.error?.message || 'Project was not saved', '⚠️', 5000);
    return result;
  }

  if (saveStatusIndicator) saveStatusIndicator.addEventListener('click', () => manualSave('Manual Trigger'));

  window.addEventListener('beforeunload', (e) => {
    if (isDirty || unresolvedAttempt) {
      e.preventDefault();
      e.returnValue = 'You have unsaved or unconfirmed changes in your project.';
      return e.returnValue;
    }
  });

  async function fetchHistory() {
    try {
      const response = await revisionFetch('/api/project/history');
      if (!response.ok) throw new Error(`History HTTP ${response.status}`);
      const data = await response.json();
      if (!Array.isArray(data.history)) throw new Error('History response is unavailable');
      historyData = data;
      btnUndo.disabled = !!historyNavigationPromise || historyData.current_index <= 0;
      btnRedo.disabled = !!historyNavigationPromise || historyData.current_index >= historyData.history.length - 1;
      historyBadge.textContent = historyData.history.length;
      renderHistoryDrawer();
      return true;
    } catch (error) {
      btnUndo.disabled = true;
      btnRedo.disabled = true;
      console.error('Error fetching history:', error);
      return false;
    }
  }

  async function navigateHistory(kind, payload = null) {
    if (historyNavigationPromise) return historyNavigationPromise;
    historyNavigationPromise = (async () => {
      try {
        if (!projectState) throw saveError('No committed project is available; resolve the project status before editing history.', saveBlockedReason || 'error');
        await flushPendingSave();
        const generation = localEditGeneration;
        const attempt = { kind, operationId: operationId(), expectedRevision: projectState.revision, generation };
        updateSaveIndicator('saving', kind === 'restore' ? 'Restoring…' : kind === 'undo' ? 'Undoing…' : 'Redoing…');
        btnUndo.disabled = true;
        btnRedo.disabled = true;
        const data = await requestCommittedMutation(`/api/project/${kind}`, payload, attempt);
        if (generation !== localEditGeneration) throw saveError('History changed on the server while local edits were made. Local edits are kept.', 'conflict');
        acceptCommittedState(data.state, generation);
        saveBlockedReason = null;
        updateSaveIndicator('saved', 'Saved');
        if (kind === 'restore') historyDrawer.classList.remove('open');
        showToast(kind === 'undo' ? 'Undo saved' : kind === 'redo' ? 'Redo saved' : 'History snapshot restored', kind === 'redo' ? '↷' : '↶');
        return data;
      } catch (error) {
        queuedSave = null;
        const result = reportSaveFailure(error);
        settleSaveWaiters(result);
        showToast(error.message, '⚠️', 5000);
        return result;
      } finally {
        historyNavigationPromise = null;
        await fetchHistory();
      }
    })();
    return historyNavigationPromise;
  }

  function handleUndo() { return navigateHistory('undo'); }
  function handleRedo() { return navigateHistory('redo'); }
  btnUndo.addEventListener('click', handleUndo);
  btnRedo.addEventListener('click', handleRedo);
  btnToggleHistory.addEventListener('click', () => historyDrawer.classList.toggle('open'));
  btnCloseHistory.addEventListener('click', () => historyDrawer.classList.remove('open'));

  function renderHistoryDrawer() {
    historyItemsList.innerHTML = '';
    historyData.history.forEach((h, idx) => {
      const item = document.createElement('div');
      item.className = `history-item ${idx === historyData.current_index ? 'current' : ''}`;
      item.innerHTML = `<div class="history-item-desc">${escapeHtml(h.description)}</div><div class="history-item-time">${new Date(h.timestamp * 1000).toLocaleTimeString()}</div>`;
      item.addEventListener('click', () => navigateHistory('restore', { index: idx }));
      historyItemsList.appendChild(item);
    });
  }

  function formatTime(seconds) {
    const mins = Math.floor(seconds / 60);
    const secs = (seconds % 60).toFixed(1);
    return `${mins.toString().padStart(2, '0')}:${secs.padStart(4, '0')}`;
  }

  // -------------------------------------------------------------
  // 13. Smart Chunked Whisper Transcription Handler
  // -------------------------------------------------------------
  const chunkProgressLane = document.getElementById('chunkProgressLane');
  const btnCancelTranscription = document.getElementById('btnCancelTranscription');
  let transcribeJobId = storedJobId('transcribe'), transcribeJobState = null;
  let transcribePollTimer = null, transcribePollGeneration = 0, transcribeStarting = false, transcribeCancelling = false;
  function stopTranscribePolling() {
    clearTimeout(transcribePollTimer); transcribePollTimer = null; transcribePollGeneration++;
  }
  function renderTranscribeJob(job) {
    transcribeJobState = job;
    if (transcribeProgressBox) transcribeProgressBox.style.display = 'block';
    const progress = Math.max(0, Math.min(100, Number(job.progress) || 0));
    if (transcribeProgressPct) transcribeProgressPct.textContent = `${progress}%`;
    if (transcribeProgressBar) transcribeProgressBar.style.width = `${progress}%`;
    if (transcribeStatusMsg) transcribeStatusMsg.textContent = jobMessage(job);
    if (btnRunTranscription) btnRunTranscription.disabled = job.status === 'recovery_required' || !terminalJobStates.has(job.status) || (typeof window !== 'undefined' && window.NeptuneCanonicalView?.transcriptionTarget?.(projectState)?.allowed===false);
    if (btnCancelTranscription) {
      btnCancelTranscription.hidden = terminalJobStates.has(job.status);
      btnCancelTranscription.disabled = transcribeCancelling || job.status === 'cancel_requested';
    }
    const chunks = job.metadata?.chunks_info || job.chunks_info;
    if (chunkProgressLane && chunks?.length) {
      chunkProgressLane.innerHTML = '';
      chunks.forEach(c => {
        const pill = document.createElement('div');
        pill.className = `chunk-pill-card ${c.status}`;
        const statusText = c.status === 'completed' ? `${c.words_count || 0} words` : c.status === 'processing' ? 'Transcribing...' : 'Pending';
        pill.textContent = `Chunk ${c.index}: ${Number(c.start).toFixed(1)}s - ${Number(c.end).toFixed(1)}s · ${statusText}`;
        chunkProgressLane.appendChild(pill);
      });
    }
  }

  if (btnRunTranscription) {
    btnRunTranscription.addEventListener('click', async () => {
      if (transcribeStarting) return;
      if (transcribeJobState?.status === 'recovery_required') return;
      transcribeStarting = true;
      if (transcribeJobId && !terminalJobStates.has(transcribeJobState?.status)) {
        try {
          const job = await jobRequest(`/api/jobs/${encodeURIComponent(transcribeJobId)}`);
          if (job.job_id !== transcribeJobId) throw Error('Transcription status returned a different job identity.');
          renderTranscribeJob(job);
          if (job.status === 'recovery_required') { transcribeStarting = false; return; }
          if (!terminalJobStates.has(job.status)) { pollTranscribeStatus(); transcribeStarting = false; return; }
        } catch (err) {
          if (transcribeStatusMsg) transcribeStatusMsg.textContent = `Transcription status unavailable: ${err.message}. The retained job has not been confirmed stopped.`;
          transcribeStarting = false; return;
        }
      }
      const model = whisperModelSelect ? whisperModelSelect.value : 'large-v3';
      const lang = whisperLangSelect ? whisperLangSelect.value : 'auto';
      const target=typeof window === 'undefined' ? null : window.NeptuneCanonicalView?.transcriptionTarget?.(projectState);
      if(target?.allowed===false){
        if(transcribeProgressBox)transcribeProgressBox.style.display='block';
        if(transcribeStatusMsg)transcribeStatusMsg.textContent=target.reason;
        transcribeStarting=false;return;
      }

      if (transcribeProgressBox) transcribeProgressBox.style.display = 'block';
      if (transcribeProgressPct) transcribeProgressPct.textContent = '0%';
      if (transcribeProgressBar) transcribeProgressBar.style.width = '0%';
      if (transcribeStatusMsg) transcribeStatusMsg.textContent = `Initializing Whisper ${model} with smart silence chunking...`;
      btnRunTranscription.disabled = true;
      if (chunkProgressLane) chunkProgressLane.innerHTML = '';

      try {
        const result = await jobRequest('/api/transcribe', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ model_size: model, language: lang, ...(target?.clip_id?{clip_id:target.clip_id}:{}) })
        });
        if (typeof result.job_id !== 'string' || !result.job_id) throw Error('Transcription did not return a job identity. Inspect Jobs before retrying.');
        transcribeJobId = result.job_id; rememberJobId('transcribe', transcribeJobId);
        if (result.job?.job_id === transcribeJobId) renderTranscribeJob(result.job);
        else if (transcribeStatusMsg) transcribeStatusMsg.textContent = 'Job admitted. Checking worker status…';
        pollTranscribeStatus();
      } catch (err) {
        if (transcribeStatusMsg) transcribeStatusMsg.textContent = `Error: ${err.message}`;
        btnRunTranscription.disabled = target?.allowed===false;
      } finally { transcribeStarting = false; }
    });
  }

  if (btnCancelTranscription) btnCancelTranscription.addEventListener('click', async () => {
    if (!transcribeJobId || transcribeCancelling || terminalJobStates.has(transcribeJobState?.status)) return;
    const id = transcribeJobId;
    transcribeCancelling = true; btnCancelTranscription.disabled = true;
    try {
      await jobRequest(`/api/jobs/${encodeURIComponent(id)}/cancel`, {method: 'POST'});
      if (id === transcribeJobId) pollTranscribeStatus();
    } catch (err) { if (transcribeStatusMsg) transcribeStatusMsg.textContent = `Cancellation could not be confirmed: ${err.message}`; }
    finally { transcribeCancelling = false; btnCancelTranscription.disabled = transcribeJobState?.status === 'cancel_requested'; }
  });

  function pollTranscribeStatus() {
    stopTranscribePolling();
    const token = transcribePollGeneration, id = transcribeJobId;
    async function poll() {
      if (!id || id !== transcribeJobId || token !== transcribePollGeneration) return;
      try {
        const job = await jobRequest(`/api/jobs/${encodeURIComponent(id)}`);
        if (id !== transcribeJobId || token !== transcribePollGeneration) return;
        if (job.job_id !== id) throw Error('Transcription status returned a different job identity.');
        const previous = transcribeJobState?.status;
        renderTranscribeJob(job);
        if (terminalJobStates.has(job.status)) {
          if (job.status === 'completed' && previous !== 'completed') await initProject();
          return;
        }
      } catch (err) {
        if (id !== transcribeJobId || token !== transcribePollGeneration) return;
        if (transcribeStatusMsg) transcribeStatusMsg.textContent = `Transcription status unavailable: ${err.message}. Monitoring the same job.`;
      }
      if (token === transcribePollGeneration) transcribePollTimer = setTimeout(poll, 1000);
    }
    poll();
  }

  async function resumeBackgroundJobs() {
    if (exportJobId) {
      const id = exportJobId, token = exportPollGeneration;
      try {
        const job = await jobRequest(`/api/jobs/${encodeURIComponent(id)}`);
        if (id !== exportJobId || token !== exportPollGeneration) return;
        if (job.job_id !== id) throw Error('Export status returned a different job identity.');
        renderExportJob(job);
        if (job.status !== 'completed') { exportModal.classList.add('open'); pollExportProgress(); }
      } catch (err) { exportStatusMessage.textContent = `Retained export status unavailable: ${err.message}`; }
    }
    if (transcribeJobId) pollTranscribeStatus();
  }

  // -------------------------------------------------------------
  // 14. Autonomous AI Reel Director — reviewed Reel workflow
  // -------------------------------------------------------------
  const btnAutoAIEdit = document.getElementById('btnAutoAIEdit');
  const btnViewAIDecisions = document.getElementById('btnViewAIDecisions');

  if (btnAutoAIEdit) {
    btnAutoAIEdit.addEventListener('click', async () => {
      await window.NeptuneReelWorkflow.open();
    });
  }

  if (btnViewAIDecisions) {
    btnViewAIDecisions.addEventListener('click', () => {
      window.NeptuneReelWorkflow.open();
    });
  }

  // =============================================================
  // 15. Studio Toast Notification System
  // =============================================================
  let toastTimer = null;
  function showToast(msg, icon = '✓', duration = 3000) {
    const toast = document.getElementById('studioToast');
    const toastMsg = document.getElementById('studioToastMsg');
    const toastIcon = document.getElementById('studioToastIcon');
    if (!toast) return;
    if (toastMsg) toastMsg.textContent = msg;
    if (toastIcon) toastIcon.textContent = icon;
    toast.classList.add('show');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toast.classList.remove('show');
    }, duration);
  }

  // =============================================================
  // 16. Desktop Dropdown Menus Controller (File, Edit, Clip, etc.)
  // =============================================================
  let isAnyMenuOpen = false;
  const menuGroups = document.querySelectorAll('.menu-dropdown-group');

  function closeAllMenus() {
    menuGroups.forEach(grp => {
      grp.classList.remove('open');
      const btn = grp.querySelector('.menu-item-btn');
      if (btn) {
        btn.setAttribute('aria-expanded', 'false');
        btn.classList.remove('active-menu');
      }
    });
    isAnyMenuOpen = false;
  }

  function openMenu(grp) {
    closeAllMenus();
    grp.classList.add('open');
    const btn = grp.querySelector('.menu-item-btn');
    if (btn) {
      btn.setAttribute('aria-expanded', 'true');
      btn.classList.add('active-menu');
    }
    isAnyMenuOpen = true;
  }

  menuGroups.forEach(grp => {
    const btn = grp.querySelector('.menu-item-btn');
    if (!btn) return;

    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const isOpen = grp.classList.contains('open');
      if (isOpen) {
        closeAllMenus();
      } else {
        openMenu(grp);
      }
    });

    btn.addEventListener('mouseenter', () => {
      if (isAnyMenuOpen && !grp.classList.contains('open')) {
        openMenu(grp);
      }
    });
  });

  document.addEventListener('click', (e) => {
    if (!e.target.closest('.desktop-menu-strip')) {
      closeAllMenus();
    }
  });

  // Modal backdrop click-to-dismiss
  document.querySelectorAll('.modal-overlay').forEach(modal => {
    modal.addEventListener('click', (e) => {
      if (e.target === modal) {
        modal.classList.remove('open');
        modal.style.display = 'none';
      }
    });
  });

  function closeAllModals() {
    closeAllMenus();
    const shortcutsModal = document.getElementById('shortcutsModal');
    const aboutModal = document.getElementById('aboutModal');
    const searchModal = document.getElementById('searchModal');
    const exportProgressModal = document.getElementById('exportProgressModal');
    if (shortcutsModal) {
      shortcutsModal.classList.remove('open');
      shortcutsModal.style.display = 'none';
    }
    if (aboutModal) {
      aboutModal.classList.remove('open');
      aboutModal.style.display = 'none';
    }
    if (searchModal) searchModal.classList.remove('open');
    if (historyDrawer) historyDrawer.classList.remove('open');
    if (exportProgressModal && !exportProgressModal.classList.contains('exporting')) {
      exportProgressModal.style.display = 'none';
    }
  }

  // Fullscreen Monitor Toggle Helper
  function toggleFullscreen() {
    const monitor = document.getElementById('videoContainer') || videoPlayer;
    if (!monitor) return;
    if (!document.fullscreenElement) {
      if (monitor.requestFullscreen) {
        monitor.requestFullscreen().catch(() => {});
      }
    } else {
      if (document.exitFullscreen) {
        document.exitFullscreen().catch(() => {});
      }
    }
  }

  // Project Rename Header Pill
  const projectNameDisplay = document.getElementById('projectNameDisplay');
  if (projectNameDisplay) {
    projectNameDisplay.style.cursor = 'pointer';
    projectNameDisplay.title = 'Click to rename project';
    projectNameDisplay.addEventListener('click', () => {
      const currentName = projectNameDisplay.textContent.replace('Project • ', '');
      const newName = prompt('Enter project name:', currentName);
      if (newName && newName.trim()) {
        projectNameDisplay.textContent = `Project • ${newName.trim()}`;
        if (projectState) {
          if (!projectState.project_meta) projectState.project_meta = {};
          projectState.project_meta.name = newName.trim();
          projectState.project_name = newName.trim();
        }
        saveProjectState(`Renamed project to: ${newName.trim()}`, true);
        showToast(`Project renamed to "${newName.trim()}"`, '🏷️');
      }
    });
  }

  // Video Import Handler
  const mediaFileInput = document.getElementById('mediaFileInput');
  if (mediaFileInput) {
    mediaFileInput.addEventListener('change', async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      if (typeof cancelPendingDebouncedSave === 'function') {
        cancelPendingDebouncedSave();
      }
      showToast(`Uploading ${file.name}...`, '⏳', 15000);
      const formData = new FormData();
      formData.append('file', file);
      try {
        const res = await revisionFetch('/api/upload', {
          method: 'POST',
          body: formData
        });
        if (!res.ok) {
          const err = await res.json();
          throw new Error(err.message || 'Upload failed');
        }
        showToast(`Video asset loaded: ${file.name}`, '✓', 4000);
        videoPlayer.src = `/video/base?t=${Date.now()}`;
        videoPlayer.load();
        await initProject();
        if (sourceVideoName) sourceVideoName.textContent = file.name;
        if (projectNameDisplay) projectNameDisplay.textContent = `Project • ${file.name.replace(/\.[^/.]+$/, '')}`;
      } catch (err) {
        console.error('Upload failed:', err);
        showToast(`Upload failed: ${err.message}`, '⚠️', 5000);
      } finally {
        mediaFileInput.value = '';
      }
    });
  }

  // New Project Action
  function triggerNewProject() {
    const ok = confirm("Create a new project session?\n\nThis will clear current subtitles and B-roll overlays from the timeline so you can start a fresh cut.");
    if (!ok) return;
    if (typeof cancelPendingDebouncedSave === 'function') {
      cancelPendingDebouncedSave();
    }
    if (projectState) {
      projectState.subtitles = [];
      projectState.overlays = [];
      saveProjectState("New Blank Project Session", true);
      renderTranscriptList();
      renderOverlaysList();
      renderTimeline();
      seekTimelineTime(0);
      if (bgmAudio) bgmAudio.currentTime = 0;
      showToast("✨ Started new project session", "✨", 4000);
    }
  }

  // Revert Project Action
  async function triggerRevertProject() {
    const ok = confirm("Revert project to last saved server state?\n\nUnsaved timeline modifications will be discarded.");
    if (!ok) return;
    if (typeof cancelPendingDebouncedSave === 'function') {
      cancelPendingDebouncedSave();
    }
    if (retrySavePromise) await retrySavePromise;
    if (inFlightSavePromise) await inFlightSavePromise;
    if (historyNavigationPromise) await historyNavigationPromise;
    if (await initProject(true)) showToast('Project reverted to committed state', '↺', 4000);
  }

  // Wire Individual Menu Action Listeners
  const bindAction = (id, handler) => {
    const el = document.getElementById(id);
    if (el) {
      el.addEventListener('click', (e) => {
        e.stopPropagation();
        closeAllMenus();
        handler(e);
      });
    }
  };

  // 1. File Menu
  bindAction('menuActionNewProject', () => triggerNewProject());
  bindAction('menuActionSaveProject', () => {
    manualSave('Project Saved by User');
  });
  bindAction('menuActionRevertProject', () => triggerRevertProject());
  bindAction('menuActionImportMedia', () => {
    if (mediaFileInput) mediaFileInput.click();
  });
  bindAction('menuActionExportMP4', () => {
    switchStep(4);
    if (btnExportVideo) {
      btnExportVideo.scrollIntoView({ behavior: 'smooth', block: 'center' });
      btnExportVideo.focus();
    }
    showToast('Master Render & Export pipeline active', '🎬');
  });

  // 2. Edit Menu
  bindAction('menuActionUndo', () => {
    handleUndo();
  });
  bindAction('menuActionRedo', () => {
    handleRedo();
  });
  bindAction('menuActionRazorSplit', () => {
    if (btnRazorSplit) btnRazorSplit.click();
  });
  bindAction('menuActionRippleDelete', () => {
    if (btnRippleDelete) btnRippleDelete.click();
  });
  bindAction('menuActionToggleHistory', () => {
    if (historyDrawer) historyDrawer.classList.toggle('open');
    showToast('Edit history panel toggled', '📜');
  });

  // 3. Clip Menu
  bindAction('menuActionAddBRoll', () => {
    switchStep(3);
    if (btnOpenVisualAdder) btnOpenVisualAdder.click();
    showToast('Insert B-Roll Media dialog opened', '🎞');
  });
  bindAction('menuActionToggleBold', () => {
    if (btnToggleBold) btnToggleBold.click();
    showToast('Subtitle Bold toggled', '𝗕');
  });
  bindAction('menuActionToggleItalic', () => {
    if (btnToggleItalic) btnToggleItalic.click();
    showToast('Subtitle Italic toggled', '𝘐');
  });
  bindAction('menuActionToggleV2', () => {
    if (btnToggleVisV2) btnToggleVisV2.click();
    showToast(`Subtitle Track (V2): ${trackVisV2 ? 'Visible' : 'Muted'}`, '👁');
  });
  bindAction('menuActionToggleV1', () => {
    if (btnToggleVisV1) btnToggleVisV1.click();
    showToast(`Visuals Track (V1): ${trackVisV1 ? 'Visible' : 'Muted'}`, '👁');
  });

  // 4. Timeline Menu
  bindAction('menuActionToggleSnap', () => {
    if (btnSnapToggle) btnSnapToggle.click();
    showToast(`Magnetic Snapping: ${isSnappingEnabled ? 'Enabled' : 'Disabled'}`, '🧲');
  });
  bindAction('menuActionFitTimeline', () => {
    setTimelineZoom(1.0);
    showToast('Timeline fit to sequence (100%)', '⤢');
  });
  bindAction('menuActionZoomIn', () => {
    setTimelineZoom(timelineZoom + 0.25);
    showToast(`Timeline Zoom: ${Math.round(timelineZoom * 100)}%`, '🔍');
  });
  bindAction('menuActionZoomOut', () => {
    setTimelineZoom(timelineZoom - 0.25);
    showToast(`Timeline Zoom: ${Math.round(timelineZoom * 100)}%`, '🔍');
  });
  bindAction('menuActionZoomReset', () => {
    setTimelineZoom(1.0);
    showToast('Timeline Zoom reset to 100%', '🔍');
  });
  bindAction('menuActionLockVideo', () => {
    if (btnLockV1) btnLockV1.click();
    if (btnLockV2) btnLockV2.click();
    showToast(`Video Tracks Lock: ${trackLockV1 ? 'LOCKED' : 'UNLOCKED'}`, '🔒');
  });
  bindAction('menuActionLockAudio', () => {
    if (btnLockA1) btnLockA1.click();
    if (btnLockA2) btnLockA2.click();
    showToast(`Audio Tracks Lock: ${trackLockA1 ? 'LOCKED' : 'UNLOCKED'}`, '🔒');
  });

  // 5. View Menu
  bindAction('menuActionViewSubtitles', () => {
    switchStep(1);
    showToast('Workspace: Subtitles & Typography', '📑');
  });
  bindAction('menuActionViewBRoll', () => {
    switchStep(3);
    showToast('Workspace: B-Roll Media Assets', '🎞');
  });
  bindAction('menuActionViewAudio', () => {
    switchStep(4);
    showToast('Workspace: Audio Mix & Export', '🎚');
  });
  bindAction('menuActionToggleSafeArea', () => {
    if (btnToggleSafeArea) btnToggleSafeArea.click();
    showToast('9:16 Safe Margins toggled', '📐');
  });
  bindAction('menuActionToggleFullscreen', () => {
    toggleFullscreen();
    showToast('Fullscreen Monitor toggled', '🖥');
  });

  // 6. Playback Menu
  bindAction('menuActionPlayPause', () => togglePlayPause());
  bindAction('menuActionToStart', () => {
    if (btnToStart) btnToStart.click();
    showToast('Jumped to Sequence Start (00:00:00)', '⏮');
  });
  bindAction('menuActionToEnd', () => {
    if (btnToEnd) btnToEnd.click();
    showToast('Jumped to Sequence End', '⏭');
  });
  bindAction('menuActionStepBack', () => {
    if (btnStepBack) btnStepBack.click();
    showToast('Stepped 1 Frame Back', '◀');
  });
  bindAction('menuActionStepForward', () => {
    if (btnStepForward) btnStepForward.click();
    showToast('Stepped 1 Frame Forward', '▶');
  });
  bindAction('menuActionToggleLoop', () => {
    if (btnLoop) btnLoop.click();
    showToast(`Loop Playback: ${videoPlayer.loop ? 'ON' : 'OFF'}`, '🔁');
  });
  bindAction('menuActionToggleMute', () => {
    if (btnMuteToggle) btnMuteToggle.click();
    showToast(`Master Audio: ${videoPlayer.muted ? 'MUTED' : 'ACTIVE'}`, '🔇');
  });

  // 7. Help Menu
  bindAction('menuActionAIDecisions', () => {
    if (btnAutoAIEdit) {
      btnAutoAIEdit.click();
    }
    showToast('AI Director Decision Audit Log', '🤖');
  });
  bindAction('menuActionShortcuts', () => {
    const modal = document.getElementById('shortcutsModal');
    if (modal) {
      modal.classList.add('open');
      modal.style.display = 'flex';
    }
    showToast('Keyboard Shortcuts Cheatsheet', '⌨️');
  });
  bindAction('menuActionAbout', () => {
    const modal = document.getElementById('aboutModal');
    if (modal) {
      modal.classList.add('open');
      modal.style.display = 'flex';
    }
    showToast('About Neptune Edit Studio 2.0', 'ℹ️');
  });

  // Shortcuts Modal Buttons
  const btnCloseShortcutsModal = document.getElementById('btnCloseShortcutsModal');
  const btnDismissShortcutsModal = document.getElementById('btnDismissShortcutsModal');
  const shortcutsModal = document.getElementById('shortcutsModal');
  if (btnCloseShortcutsModal && shortcutsModal) {
    btnCloseShortcutsModal.addEventListener('click', () => {
      shortcutsModal.classList.remove('open');
      shortcutsModal.style.display = 'none';
    });
  }
  if (btnDismissShortcutsModal && shortcutsModal) {
    btnDismissShortcutsModal.addEventListener('click', () => {
      shortcutsModal.classList.remove('open');
      shortcutsModal.style.display = 'none';
    });
  }

  // About Modal Buttons
  const btnCloseAboutModal = document.getElementById('btnCloseAboutModal');
  const btnDismissAboutModal = document.getElementById('btnDismissAboutModal');
  const aboutModal = document.getElementById('aboutModal');
  if (btnCloseAboutModal && aboutModal) {
    btnCloseAboutModal.addEventListener('click', () => {
      aboutModal.classList.remove('open');
      aboutModal.style.display = 'none';
    });
  }
  if (btnDismissAboutModal && aboutModal) {
    btnDismissAboutModal.addEventListener('click', () => {
      aboutModal.classList.remove('open');
      aboutModal.style.display = 'none';
    });
  }

  window.neptuneReloadProject = initProject;
  initProject().finally(resumeBackgroundJobs);
});
