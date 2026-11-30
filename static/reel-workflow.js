/* Main Studio integration above the existing Creative Director trust boundary. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const api = '/api/creative-director/reels';
  let revision = null, run = null, sources = [], music = null, busy = false;
  let pollTimer = null, generation = 0, evidenceKey = '', draftKey = '', previousFocus;
  const pending = new Set();
  const runningPhases = new Set(['analyzing', 'designing', 'drafting', 'exporting', 'reviewing_sources', 'preparing_edit', 'preflighting', 'local_preview', 'cancel_requested']);

  function safeUrl(value) {
    if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//')) return null;
    const url = new URL(value, location.origin);
    if (url.origin !== location.origin || !['/api/', '/output_videos/'].some(prefix => url.pathname.startsWith(prefix))) return null;
    return url.href;
  }
  function unwrap(value) { return value?.run || value; }
  function error(message) { $('reelError').textContent = String(message); $('reelError').hidden = false; }
  function currentRevision() { return run?.applied_revision ?? run?.revision ?? run?.expected_revision ?? run?.request?.expected_revision ?? revision; }
  function stopPolling() { clearTimeout(pollTimer); pollTimer = null; generation += 1; }
  function abortRequests() { for (const controller of pending) controller.abort(); }
  async function request(path, body, multipart = false) {
    const controller = new AbortController(); pending.add(controller);
    let timedOut = false;
    const timeout = setTimeout(() => { timedOut = true; controller.abort(); }, 120000);
    try {
      const options = {cache: 'no-store', signal: controller.signal};
      if (body !== undefined) {
        options.method = 'POST';
        options.body = multipart ? body : JSON.stringify(body);
        if (!multipart) options.headers = {'Content-Type': 'application/json'};
      }
      const response = await fetch(path, options);
      let value;
      try { value = await response.json(); } catch (_) { throw Error(`Request failed: HTTP ${response.status}`); }
      if (!response.ok) {
        const reason = value.error || value.message || value.detail || `HTTP ${response.status}`;
        throw Error(typeof reason === 'string' ? reason : JSON.stringify(reason));
      }
      return value;
    } catch (e) {
      if (timedOut) throw Error('The request timed out. Inspect the current run and Studio project before retrying; a transmitted operation may have completed.');
      throw e;
    } finally { clearTimeout(timeout); pending.delete(controller); }
  }
  function controls() {
    const active = runningPhases.has(run?.phase) || run?.export_phase === 'exporting' || run?.export_status === 'processing';
    for (const id of ['reelSourcesInput', 'reelMusicInput', 'reelClearSources', 'reelRemoveMusic', 'reelSourceAudioPolicy']) $(id).disabled = busy || active || run?.kind === 'finishing';
    $('reelPrepare').disabled = busy || active || !sources.length || run?.kind === 'finishing';
    $('reelMeasured').disabled = busy || active || !run || run.stale || run?.kind === 'finishing' || !['evidence_ready', 'draft_ready'].includes(run.phase);
    $('reelPropose').disabled = $('reelMeasured').disabled;
    $('reelCancel').disabled = busy || !run || ['applied', 'cancelled', 'failed', 'cancel_requested', 'interrupted', 'recovery_required'].includes(run.phase);
    $('reelApply').disabled = busy || active || run?.stale || run?.phase !== 'draft_ready' || !$('reelReviewed').checked || $('reelAssessment').value.trim().length < 30;
    $('reelExport').disabled = busy || active || run?.stale || run?.phase !== 'applied';
    window.NeptuneReelFinishing?.controls();
    window.NeptuneReelEditorial?.controls();
  }
  function action(fn) {
    return async event => {
      event?.preventDefault();
      if (busy) return;
      busy = true; $('reelError').hidden = true; controls();
      try { await fn(); } catch (e) { if (e.name !== 'AbortError') error(e.message); }
      finally { busy = false; controls(); }
    };
  }
  async function projectRevision() {
    const state = await request('/api/project');
    revision = state.revision ?? state.state?.revision;
    if (!Number.isInteger(revision)) throw Error('The current project revision is unavailable.');
    return revision;
  }
  function renderSources() {
    const list = $('reelSources'); list.replaceChildren();
    sources.forEach((source, index) => {
      const row = document.createElement('li');
      const name = source.original_name || source.uri;
      row.textContent = `${index + 1}. ${name} · ${source.width || '?'} × ${source.height || '?'}${source.duration_us ? ` · ${(source.duration_us / 1e6).toFixed(2)}s` : ''}`;
      list.append(row);
    });
    $('reelMusicName').textContent = music ? `Selected: ${music.original_name || music.uri}` : 'No soundtrack selected.';
    controls();
  }
  async function importFile(file, kind) {
    const form = new FormData(); form.append('file', file); form.append('kind', kind);
    form.append('expected_revision', await projectRevision());
    const result = await request(`${api}/import`, form, true);
    const media = result.media || result.asset || result.source || result;
    const uri = result.uri || result.source_uri || media.resolver_uri;
    if (!uri) throw Error('The imported asset did not return a managed source identity.');
    return {...media, uri, original_name: media.original_name || file.name, kind};
  }
  function actor() {
    const name = $('reelActorName').value.trim();
    if (name.length < 2) throw Error('Name the declared creative operator.');
    return {kind: $('reelActorKind').value, name};
  }
  function imageRows(value) {
    if (Array.isArray(value)) return value;
    return Object.entries(value || {}).map(([id, row]) => ({id, ...row}));
  }
  function renderEvidence() {
    const key = `${run?.id || ''}:${Object.keys(run?.images || {}).length}`;
    if (key === evidenceKey) return;
    evidenceKey = key;
    const rows = imageRows(run?.images);
    $('reelEvidenceSection').hidden = !rows.length;
    $('reelEvidence').replaceChildren();
    rows.forEach(row => {
      const url = safeUrl(row.url); if (!url) return;
      const figure = document.createElement('figure'), link = document.createElement('a');
      link.href = url; link.target = '_blank'; link.rel = 'noopener';
      const picture = document.createElement('img'); picture.src = url; picture.loading = 'lazy';
      const source = (run.sources || []).find(item => item.media_id === row.media_id);
      const finishing = run?.kind === 'finishing', stamp = finishing ? row.output_us ?? row.time_us ?? 0 : row.source_us || 0;
      picture.alt = `${finishing ? 'Current timeline' : 'Actual source'} evidence: ${source?.original_name || row.clip_id || row.media_id || 'source'} at ${(Number(stamp) / 1e6).toFixed(2)} seconds`;
      const caption = document.createElement('figcaption');
      caption.textContent = `${source?.original_name || row.clip_id || row.media_id || ''} · ${(Number(stamp) / 1e6).toFixed(2)}s ${finishing ? 'output' : 'source'} · ${row.id || row.image_id || ''}`;
      link.append(picture); figure.append(link, caption); $('reelEvidence').append(figure);
    });
    if (run?.suggested_shots?.length && !$('reelProposal').value.trim()) {
      $('reelProposal').value = JSON.stringify(run.suggested_shots.map(shot => ({
        media_id: shot.media_id, start_us: shot.start_us, end_us: shot.end_us,
        image_ids: shot.image_ids || [], reason: shot.reason || 'Review this candidate range before selecting it'
      })), null, 2);
    }
  }
  function setVideo(id, value) {
    const node = $(id), url = safeUrl(value);
    if (url && node.src !== url) { node.src = url; node.load(); }
    else if (!url && node.hasAttribute('src')) { node.pause(); node.removeAttribute('src'); node.load(); }
    return !!url;
  }
  function renderDraft() {
    const draft = run?.draft;
    $('reelDraftSection').hidden = !draft?.preview_url;
    $('reelOriginalCaption').textContent = run?.kind === 'finishing' ? 'Current editable Reel · exact source edit and soundtrack' : `Original picture · same selected edit${run?.request?.music_uri ? ' and music' : ''}`;
    $('reelDraftVideo').parentElement.querySelector('figcaption').textContent = run?.kind === 'finishing' || run?.request?.music_uri ? 'Neptune draft with sound' : 'Neptune draft · silent picture edit';
    if (!draft) return;
    const key = draft.receipt_sha256 || draft.preview_url;
    if (key !== draftKey) {
      draftKey = key; $('reelReviewed').checked = false; $('reelAssessment').value = '';
      setVideo('reelDraftVideo', draft.preview_url);
      $('reelOriginalFigure').hidden = !setVideo('reelOriginalVideo', draft.original_url);
    }
    const origin = run.finish_proposal?.actor?.kind || run.proposal?.actor?.kind || draft.actor?.kind || draft.author?.kind || draft.provenance?.origin || 'Recorded planning decisions';
    $('reelDraftNote').textContent = `${origin} · ${run.stale ? 'Historical review snapshot. Prepare a fresh review before proposing, applying or exporting this run; the current Studio edit remains editable.' : run.phase === 'applied' ? 'Applied to the editable Studio timeline.' : 'Rendered proposal; the current Studio timeline is preserved until Apply.'}`;
    $('reelVersions').replaceChildren();
    (run.versions || []).forEach((version, index) => {
      const url = safeUrl(version.preview_url || version.draft?.preview_url); if (!url) return;
      const link = document.createElement('a'); link.href = url; link.target = '_blank'; link.rel = 'noopener';
      link.textContent = `Version ${version.number || version.version || index + 1} preview`; $('reelVersions').append(link);
    });
    const url = safeUrl(run.export_url || draft.export_url);
    $('reelExportLink').hidden = !url;
    if (url) $('reelExportLink').href = url;
  }
  function render() {
    if (run?.id) { try { sessionStorage.setItem('neptune-reel-review', run.id); } catch (_) { /* Storage is optional. */ } }
    const note = run?.message || run?.error || '';
    $('reelStatus').textContent = run ? `${String(run.phase || 'prepared').replaceAll('_', ' ')}${note ? ` · ${typeof note === 'string' ? note : JSON.stringify(note)}` : ''}` : 'Import your footage and provide a creative brief.';
    $('reelAudit').textContent = JSON.stringify({analysis: run?.analysis, draft: run?.draft?.report || run?.draft?.decisions,
      audio: run?.draft?.audio_report, proposal: run?.proposal,
      provenance: run?.draft?.provenance, versions: run?.versions?.map(v => ({version: v.number || v.version, receipt_sha256: v.receipt_sha256}))}, null, 2);
    renderEvidence(); renderDraft(); window.NeptuneReelFinishing?.render(run); window.NeptuneReelEditorial?.render(run); controls();
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    const token = generation;
    if (!run || $('reelWorkflow').hidden) return;
    const id = run.id;
    pollTimer = setTimeout(async () => {
      if (token !== generation || !run || $('reelWorkflow').hidden) return;
      try {
        const result = unwrap(await request(`${api}/${encodeURIComponent(id)}`));
        if (token !== generation || run?.id !== id) return;
        if (result.id !== id) throw Error('Review status returned a different run identity.');
        run = result; render();
        if (runningPhases.has(run.phase) || run.export_phase === 'exporting' || run.export_status === 'processing') schedulePoll();
      } catch (e) { if (e.name !== 'AbortError') error(e.message); }
    }, 1000);
  }
  async function open() {
    previousFocus = document.activeElement; $('reelWorkflow').hidden = false;
    $('reelClose').focus(); $('reelError').hidden = true;
    try {
      const [caps] = await Promise.all([request(`${api}/capabilities`), projectRevision()]);
      const configured = caps.autonomous_runtime_configured || caps.provider?.configured;
      $('reelProvider').textContent = configured ? 'A provider connection is configured. Actual perception, calls and author are recorded for each draft.' : 'No production vision provider is configured. Measured technical drafts and explicitly declared human / attached-agent creative directions are available.';
      if (!run) {
        let stored = null; try { stored = sessionStorage.getItem('neptune-reel-review'); } catch (_) { /* Storage is optional. */ }
        if (/^[a-f0-9]{32}$/.test(stored || '')) {
          try {
            run = unwrap(await request(`${api}/${stored}`));
            sources = (run.sources || []).map(source => ({...source, uri: source.resolver_uri}));
            music = run.request?.music_uri ? {uri: run.request.music_uri} : null;
            $('reelBrief').value = run.request?.brief || '';
            $('reelDuration').value = run.request?.target_seconds || 28;
            $('reelCanvas').value = `${run.request?.width || 720}x${run.request?.height || 1280}`;
            $('reelReplace').checked = !!run.request?.replace_current;
            $('reelRightsSource').value = run.request?.music_rights?.source || '';
            $('reelMusicRights').value = run.request?.music_rights?.status || 'user_supplied';
            $('reelSourceAudioPolicy').value = run.request?.source_audio_policy || 'preserve';
            if (run.proposal?.actor?.kind && run.proposal.actor.kind !== 'rule') {
              $('reelActorKind').value = run.proposal.actor.kind; $('reelActorName').value = run.proposal.actor.name;
              $('reelProposal').value = JSON.stringify(run.proposal.shots, null, 2);
              $('reelRationale').value = run.proposal.rationale || '';
            }
          } catch (e) { try { sessionStorage.removeItem('neptune-reel-review'); } catch (_) {} error(`Previous review could not be resumed: ${e.message}`); }
        }
      }
      if (run) { run = unwrap(await request(`${api}/${run.id}`)); render(); schedulePoll(); }
      renderSources();
    } catch (e) { if (e.name !== 'AbortError') error(e.message); }
  }
  function close() {
    $('reelWorkflow').hidden = true; stopPolling(); abortRequests();
    $('reelDraftVideo').pause(); $('reelOriginalVideo').pause();
    previousFocus?.focus();
  }
  $('reelClose').addEventListener('click', close);
  $('reelWorkflow').addEventListener('keydown', event => {
    if (event.key === 'Escape') { event.stopPropagation(); close(); }
    if (event.key === 'Tab') {
      const focusable = [...$('reelWorkflow').querySelectorAll('button, input, textarea, select, a[href], summary, video[controls]')].filter(node => !node.disabled && node.getClientRects().length);
      const first = focusable[0], last = focusable.at(-1);
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    }
  });
  $('reelSourcesInput').addEventListener('change', action(async () => {
    const files = [...$('reelSourcesInput').files];
    if (sources.length + files.length > 12) throw Error('Select up to 12 source videos or photos.');
    for (const [index, file] of files.entries()) {
      $('reelStatus').textContent = `Importing source ${index + 1} of ${files.length}: ${file.name}`;
      const imported = await importFile(file, file.type.startsWith('image/') ? 'image' : 'video');
      if (!sources.some(source => source.uri === imported.uri)) sources.push(imported);
      renderSources();
    }
    $('reelSourcesInput').value = ''; $('reelStatus').textContent = `${sources.length} sources selected. Current timeline preserved.`;
  }));
  $('reelMusicInput').addEventListener('change', action(async () => {
    const file = $('reelMusicInput').files[0]; if (!file) return;
    $('reelStatus').textContent = `Importing soundtrack: ${file.name}`;
    music = await importFile(file, 'music'); $('reelMusicInput').value = ''; renderSources();
  }));
  $('reelClearSources').addEventListener('click', () => { sources = []; renderSources(); });
  $('reelRemoveMusic').addEventListener('click', () => { music = null; renderSources(); });
  $('reelPrepare').addEventListener('click', action(async () => {
    if (!sources.length) throw Error('Import at least one source.');
    const brief = $('reelBrief').value.trim(); if (!brief) throw Error('Provide a creative brief.');
    if ($('reelSourceAudioPolicy').value === 'music_only' && !music) throw Error('Choose a soundtrack before preparing a music-only Reel.');
    if (music && !$('reelRightsSource').value.trim()) throw Error('Describe your permission to use the selected soundtrack.');
    const [width, height] = $('reelCanvas').value.split('x').map(Number);
    stopPolling(); evidenceKey = draftKey = ''; $('reelProposal').value = '';
    run = unwrap(await request(api, {expected_revision: await projectRevision(), source_uris: sources.map(source => source.uri),
      music_uri: music?.uri || null, music_rights: music ? {status: $('reelMusicRights').value, source: $('reelRightsSource').value.trim()} : {},
      brief, target_seconds: Number($('reelDuration').value), width, height, replace_current: $('reelReplace').checked,
      source_audio_policy: $('reelSourceAudioPolicy').value}));
    render(); schedulePoll();
  }));
  $('reelMeasured').addEventListener('click', action(async () => {
    run = unwrap(await request(`${api}/${run.id}/propose`, {expected_revision: currentRevision(), use_measured_proposal: true,
      revision_reason: $('reelRevisionReason').value.trim()}));
    render(); schedulePoll();
  }));
  $('reelPropose').addEventListener('click', action(async () => {
    const shots = JSON.parse($('reelProposal').value);
    if (!Array.isArray(shots) || !shots.length) throw Error('The source-range proposal must be a nonempty JSON array.');
    run = unwrap(await request(`${api}/${run.id}/propose`, {expected_revision: currentRevision(), actor: actor(), shots,
      rationale: $('reelRationale').value.trim(), uncertainties: $('reelUncertainties').value.split('\n').map(s => s.trim()).filter(Boolean), align_cuts: false,
      revision_reason: $('reelRevisionReason').value.trim()}));
    render(); schedulePoll();
  }));
  $('reelReviewed').addEventListener('change', controls); $('reelAssessment').addEventListener('input', controls);
  $('reelApply').addEventListener('click', action(async () => {
    const declared = actor();
    const result = await request(`${api}/${run.id}/apply`, {expected_revision: currentRevision(), receipt_sha256: run.draft.receipt_sha256,
      assessment: $('reelAssessment').value.trim(), actor: declared});
    if (result.run || result.phase) run = unwrap(result);
    else run = unwrap(await request(`${api}/${run.id}`));
    revision = run.applied_revision || result.revision || revision;
    await window.neptuneReloadProject?.(); render();
  }));
  $('reelExport').addEventListener('click', action(async () => {
    run = unwrap(await request(`${api}/${run.id}/export`, {expected_revision: await projectRevision()}));
    render(); schedulePoll();
  }));
  $('reelCancel').addEventListener('click', action(async () => {
    stopPolling();
    run = unwrap(await request(`${api}/${run.id}/cancel`, {expected_revision: currentRevision()}));
    render(); schedulePoll();
  }));
  window.NeptuneReelWorkflow = {open, close};
  const client = {request, action, projectRevision, actor, currentRevision,
    getRun: () => run, isBusy: () => busy,
    updateRun: value => { stopPolling(); evidenceKey = ''; run = unwrap(value);
      if (run?.sources && run.kind !== 'finishing') {
        sources = run.sources.map(source => ({...source, uri: source.resolver_uri}));
        music = run.request?.music_uri ? {uri: run.request.music_uri} : null;
        $('reelSourceAudioPolicy').value = run.request?.source_audio_policy || 'preserve';
        renderSources();
      }
      render(); schedulePoll(); },
    clearRun: () => { stopPolling(); run = null; evidenceKey = draftKey = ''; try { sessionStorage.removeItem('neptune-reel-review'); } catch (_) {} render(); }
  };
  window.NeptuneReelFinishing?.connect(client);
  window.NeptuneReelEditorial?.connect(client);
  controls();
})();
