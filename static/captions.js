(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  let state = null, generation = 0, previewGeneration = 0, imageUrl = null, busy = false, editProposal = null, editGeneration = 0;
  let designer = null;
  let accessibility = null;
  let deliveryPackage = null;
  let sequenceReview = null;
  let audition = null;
  let sequenceJob = sessionStorage.getItem('neptune.caption-sequence-job'), sequenceTimer = null, sequenceStarting = false;
  async function json(url, body) {
    const response = await fetch(url, body === undefined ? {} : {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-Neptune-Revision': String(state.revision)},
      body: JSON.stringify(body)
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.details?.rejected_actions?.[0]?.message || (typeof result.error === 'string' ? result.error : result.error?.message || result.message || 'Request failed'));
    return result;
  }
  function status(message) { $('status').textContent = message; }
  async function pollSequence() {
    if (!sequenceJob) return;
    const identity = sequenceJob;
    try {
      const result = await json(`/api/jobs/${encodeURIComponent(identity)}`);
      const job = result.job || result;
      if (sequenceJob !== identity) return;
      $('sequence-status').textContent = `${job.message || job.status} · ${Math.round(job.progress || 0)}%`;
      const terminal = ['completed', 'failed', 'cancelled', 'recovery_required'].includes(job.status);
      $('generate-sequence').disabled = !terminal; $('cancel-sequence').hidden = terminal;
      if (terminal) {
        sequenceJob = null; sessionStorage.removeItem('neptune.caption-sequence-job');
        if (job.status === 'completed') await refresh();
      } else sequenceTimer = setTimeout(pollSequence, 1200);
    } catch (error) {
      $('sequence-status').textContent = `Job status unavailable: ${error.message}. The retained job has not been confirmed stopped.`;
      $('generate-sequence').disabled = true;
      sequenceTimer = setTimeout(pollSequence, 3000);
    }
  }
  function discardEdit() { editGeneration++; editProposal = null; $('edit-proposal').hidden = true; $('proposal-summary').textContent = ''; }
  async function propose(body) {
    if (busy || !state) return;
    busy = true; discardEdit();
    const revision = state.revision, editSerial = editGeneration;
    try {
      const reading = body.operation === 'regroup';
      const result = await json(reading ? '/api/captions/reading-plan' : '/api/captions/edit-plan', reading ?
        {expected_revision: revision, target_id: body.target_ids[0], profile: $('profile').value} : {expected_revision: revision, ...body});
      if (state?.revision !== revision) throw Error('Project changed while preparing the edit.');
      if (editSerial !== editGeneration) { status('Caption inputs changed while preparing the proposal. Review the edit again.'); return; }
      editProposal = result.plan;
      $('proposal-summary').textContent = (result.reason ? result.reason + '\n\n' : '') +
        (reading && result.captions_before.length ? 'Before:\n' + result.captions_before.map(i => i.text).join(' | ') + '\n\nProposed:\n' : '') +
        result.captions_after.map(i => `${i.text}\n${(i.timeline_start_us / 1e6).toFixed(6)}–${(i.timeline_end_us / 1e6).toFixed(6)} output seconds`).join('\n\n') +
        (result.removed_ids.length ? `\n\nMerged/removed identities: ${result.removed_ids.join(', ')}` : '') +
        (reading ? `\n\nProfile: ${result.profile}. Original word times retained.\n${result.limits.join('\n')}` : '') +
        `\n\nFinal text findings: ${result.text_review.issues.length}` +
        result.text_review.issues.map(issue => `\n${issue.severity}: ${issue.target_id}: ${issue.message}`).join('');
      $('edit-proposal').hidden = false; $('apply-edit').disabled = !result.plan;
      status(result.plan ? 'Caption proposal ready; nothing saved yet.' : 'No safe reading repair proposed. Review the listed limits; nothing changed.');
    } finally { busy = false; }
  }
  function alignmentEditor(caption, track, nextCaption) {
    const details = document.createElement('details'), summary = document.createElement('summary');
    summary.textContent = 'Split, merge or edit word timing'; details.append(summary);
    const locked = !!(track.locked || caption.locked), proof = caption.metadata?.caption_source_v1;
    const note = document.createElement('p'); note.className = 'muted';
    note.textContent = proof ? `Clock: original source recording (${proof.clip_id}). Source linkage is preserved; manual timing is not automatic alignment.` : 'Clock: final output timeline. This legacy caption stays source-unbound; no historical source proof is invented.';
    details.append(note);
    const reading = document.createElement('button'); reading.type = 'button'; reading.textContent = 'Review reading repair'; reading.disabled = locked;
    reading.onclick = run(() => propose({operation: 'regroup', target_ids: [caption.item_id]})); details.append(reading);
    if (proof && /^(uploads|assets|input_videos)\//.test(proof.resolver_uri)) {
      const audio = document.createElement('audio'); audio.controls = true; audio.preload = 'none'; audio.src = '/' + proof.resolver_uri.split('/').map(encodeURIComponent).join('/');
      audio.setAttribute('aria-label', `Original recording for caption ${caption.item_id}`); details.append(audio);
    }
    if (caption.words.length > 1) {
      const label = document.createElement('label'); label.textContent = 'Split after word ';
      const select = document.createElement('select'); select.disabled = locked;
      for (let i = 1; i < caption.words.length; i++) { const option = document.createElement('option'); option.value = i; option.textContent = `${i}: ${caption.words[i - 1].word}`; select.append(option); }
      label.append(select); details.append(label);
      const split = document.createElement('button'); split.type = 'button'; split.textContent = 'Review split'; split.disabled = locked;
      split.onclick = run(() => propose({operation: 'split', target_ids: [caption.item_id], after_word: Number(select.value)})); details.append(split);
    }
    if (nextCaption) {
      const merge = document.createElement('button'); merge.type = 'button'; merge.textContent = 'Review merge with next caption'; merge.disabled = locked || nextCaption.locked;
      merge.onclick = run(() => propose({operation: 'merge', target_ids: [caption.item_id, nextCaption.item_id]})); details.append(merge);
    }
    const words = document.createElement('div'); const records = []; let confirmedInput = null;
    function numeric(labelText, value, parent) {
      const label = document.createElement('label'); label.textContent = labelText + ' ';
      const input = document.createElement('input'); input.type = 'number'; input.step = '.000001'; input.min = '0'; input.value = value === undefined ? '' : (value / 1e6).toFixed(6); input.disabled = locked; input.style.width = '125px'; label.append(input); parent.append(label); return input;
    }
    const start = numeric('Phrase start (seconds)', proof?.source_phrase_start_us ?? caption.timeline_start_us, details);
    const end = numeric('Phrase end (seconds)', proof?.source_phrase_end_us ?? caption.timeline_end_us, details);
    function addRow(word, time, afterRecord = null) {
      const row = document.createElement('div'), textLabel = document.createElement('label'); textLabel.textContent = 'Word ';
      const input = document.createElement('input'); input.value = word || ''; input.disabled = locked; textLabel.append(input); row.append(textLabel);
      const a = numeric('Start', time?.start_us, row), b = numeric('End', time?.end_us, row);
      const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = 'Remove this word'; remove.disabled = locked;
      const record = {input, a, b, keep: true, row};
      const index = afterRecord ? records.indexOf(afterRecord) + 1 : records.length;
      records.splice(index, 0, record);
      const insert = document.createElement('button'); insert.type = 'button'; insert.textContent = 'Insert word after this'; insert.disabled = locked;
      insert.onclick = () => { addRow(undefined, undefined, record); if (confirmedInput) confirmedInput.checked = false; discardEdit(); };
      remove.onclick = () => { record.keep = false; row.remove(); if (confirmedInput) confirmedInput.checked = false; discardEdit(); }; row.append(insert, remove);
      if (afterRecord) afterRecord.row.after(row); else words.append(row);
    }
    caption.words.forEach((w, i) => addRow(w.word, proof?.source_words[i] || w)); details.append(words);
    const add = document.createElement('button'); add.type = 'button'; add.textContent = 'Add word with explicit times'; add.disabled = locked;
    add.onclick = () => { addRow(); if (confirmedInput) confirmedInput.checked = false; discardEdit(); }; details.append(add);
    const label = document.createElement('label'), confirm = document.createElement('input'); confirm.type = 'checkbox'; confirm.disabled = locked;
    confirmedInput = confirm;
    details.addEventListener('input', event => { if (event.target !== confirm) confirm.checked = false; });
    label.append(confirm, document.createTextNode(' I checked these words and times against the audio.')); details.append(label);
    const review = document.createElement('button'); review.type = 'button'; review.textContent = 'Review revised alignment'; review.disabled = locked;
    function micro(input) { if (!input.value.trim() || !Number.isFinite(Number(input.value))) throw Error('Supply every phrase/word time explicitly.'); return Math.round(Number(input.value) * 1e6); }
    review.onclick = run(() => {
      if (!confirm.checked) throw Error('Check the words/times against the audio and confirm before reviewing.');
      return propose({operation: 'revise', target_ids: [caption.item_id], start_us: micro(start), end_us: micro(end),
        time_domain: proof ? 'source_media_time' : 'output_timeline_time', confirmed_against_audio: true,
        words: records.filter(r => r.keep).map(r => ({word: r.input.value, start_us: micro(r.a), end_us: micro(r.b)}))});
    }); details.append(review); return details;
  }
  function clearPreview() {
    previewGeneration++;
    $('frame').hidden = true;
    $('frame').removeAttribute('src');
    if (imageUrl) URL.revokeObjectURL(imageUrl);
    imageUrl = null;
    $('preview-status').textContent = '';
  }
  function delivery() {
    $('delivery').replaceChildren();
    if (!state || !$('track').value) return;
    for (const format of ['srt', 'vtt']) {
      const link = document.createElement('a');
      link.textContent = `Download ${format.toUpperCase()}`;
      link.href = `/api/captions/download/${format}?revision=${state.revision}&track_id=${encodeURIComponent($('track').value)}`;
      $('delivery').append(link);
    }
    const manifest = document.createElement('a'); manifest.textContent = 'Download caption manifest';
    manifest.href = `/api/captions/delivery-manifest?revision=${state.revision}&track_id=${encodeURIComponent($('track').value)}&profile=${encodeURIComponent($('profile').value)}`;
    $('delivery').append(manifest);
  }
  async function preview() {
    if (!state) return;
    const time = Number($('time').value);
    if (!Number.isFinite(time) || time < 0) throw Error('Choose a valid output time.');
    const serial = ++previewGeneration, revision = state.revision;
    $('frame').hidden = true;
    $('preview-status').textContent = 'Rendering native text…';
    const response = await fetch(`/api/composition/preview-frame?include_captions=true&time_us=${Math.round(time * 1e6)}&revision=${revision}`);
    if (!response.ok) {
      const result = await response.json();
      throw Error(result.error?.message || result.error || 'Preview failed');
    }
    if (response.headers.get('X-Neptune-Text-Contract') !== 'native-caption-postlayer-v1') throw Error('This server needs the caption review update.');
    const blob = await response.blob();
    if (serial !== previewGeneration || state?.revision !== revision) return;
    if (imageUrl) URL.revokeObjectURL(imageUrl);
    imageUrl = URL.createObjectURL(blob);
    $('frame').src = imageUrl;
    $('frame').hidden = false;
    $('preview-status').textContent = `Revision ${revision} · output ${(Number(response.headers.get('X-Neptune-Timeline-Us')) / 1e6).toFixed(3)} s`;
  }
  function render(report) {
    $('items').replaceChildren();
    $('summary').textContent = `${report.items.length} text items · ${report.issues.length} findings · ${report.has_errors ? 'Errors need attention' : report.issues.length ? 'Review warnings before delivery' : 'Structural checks passed'}`;
    const tracks = state.canonical_timeline?.tracks || [];
    const primary = tracks.find(t => t.kind === 'caption');
    for (const item of report.items) {
      const article = document.createElement('article'), title = document.createElement('h3'), text = document.createElement('p');
      article.dataset.targetId = item.id;
      article.addEventListener('input', () => { discardEdit(); designer?.invalidate(); accessibility?.invalidate(); deliveryPackage?.invalidate(); sequenceReview?.invalidate(); });
      title.textContent = `${item.kind === 'caption' ? 'Caption' : item.kind === 'sound_event' ? 'Reviewed sound cue' : item.kind === 'lyric' ? 'Verified lyric Type' : 'Creative text'} · ${(item.start_us / 1e6).toFixed(2)}–${(item.end_us / 1e6).toFixed(2)} s`;
      text.textContent = item.text;
      article.append(title, text);
      const jump = document.createElement('button'); jump.type = 'button'; jump.textContent = 'Preview this text';
      jump.onclick = run(async () => { $('time').value = ((item.start_us + Math.min(300000, (item.end_us - item.start_us) / 2)) / 1e6).toFixed(6); await preview(); });
      article.append(jump);
      if (audition && ['caption', 'sound_event'].includes(item.kind)) {
        const listen = document.createElement('button'); listen.type = 'button';
        listen.textContent = item.kind === 'sound_event' ? 'Listen to sound cue' : 'Listen to phrase';
        listen.onclick = run(() => audition.listen(item.start_us, item.end_us, item.kind === 'sound_event' ? 'Sound cue' : 'Phrase'));
        article.append(listen);
      }
      if (item.recognition) {
        const details = document.createElement('details'), summary = document.createElement('summary'), note = document.createElement('p');
        summary.textContent = 'Original recognition diagnostics'; note.textContent = `${item.recognition.status}: ${item.recognition.note}`;
        details.append(summary, note);
        for (const word of item.recognition.words) {
          const row = document.createElement('p');
          row.textContent = `${word.word}: ${word.matched_original_record ? (word.probability !== null ? 'model value ' + word.probability.toFixed(3) : 'model value unavailable') : 'no matching current-word diagnostic'} · source ${(word.source_start_us / 1e6).toFixed(3)}–${(word.source_end_us / 1e6).toFixed(3)} s`;
          if (word.context) row.textContent += ` · ${word.context.language_mode === 'requested' ? 'requested' : 'reported'} language ${word.context.reported_language || 'unknown'}` +
            (word.context.avg_logprob !== null ? ` · segment log score ${word.context.avg_logprob.toFixed(3)}` : '') + ` · model ${word.context.model}`;
          row.style.overflowWrap = 'anywhere';
          details.append(row);
        }
        article.append(details);
      }
      for (const issue of item.issues) {
        const note = document.createElement('p'); note.className = issue.severity;
        note.textContent = issue.message + (issue.actual_us !== undefined ? ` (${(issue.actual_us / 1e6).toFixed(2)} s; minimum ${(issue.required_us / 1e6).toFixed(2)} s)` : '');
        article.append(note);
      }
      const track = tracks.find(t => t.track_id === item.track_id), caption = track?.items?.find(i => i.item_id === item.id);
      if ((item.kind === 'caption' || item.kind === 'sound_event') && caption && track === primary) {
        if (designer && item.kind==='caption') article.append(designer.emphasisControl(caption));
        if (accessibility) article.append(accessibility.form(caption, !!(track.locked || track.muted || caption.locked)));
        const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = item.kind==='sound_event' ? 'Review sound cue removal' : 'Review caption removal'; remove.disabled = !!(track.locked || caption.locked);
        remove.onclick = run(() => propose({operation: 'remove', target_ids: [caption.item_id]})); article.append(remove);
      }
      if (item.kind === 'caption' && caption?.words?.length && track === primary) {
        const fields = document.createElement('div'); fields.className = 'words'; const inputs = [];
        caption.words.forEach((word, index) => {
          const label = document.createElement('label'); label.textContent = `Word ${index + 1} `;
          const input = document.createElement('input'); input.value = word.word; input.disabled = !!(track.locked || caption.locked); label.append(input); fields.append(label); inputs.push(input);
          if (audition) {
            const listen = document.createElement('button'); listen.type = 'button'; listen.textContent = `Listen to word ${index + 1}`;
            listen.disabled = !(Number.isSafeInteger(word.start_us) && Number.isSafeInteger(word.end_us) && word.start_us >= 0 && word.end_us > word.start_us);
            listen.onclick = run(() => audition.listen(word.start_us, word.end_us, `Word ${index + 1}`)); fields.append(listen);
          }
        });
        const save = document.createElement('button'); save.type = 'button'; save.textContent = 'Save timed-word correction'; save.disabled = !!(track.locked || caption.locked);
        save.onclick = run(async () => {
          if (busy) return;
          busy = true; save.disabled = true;
          try {
            await json('/api/edit-plan/apply', {plan: {expected_revision: state.revision, origin: 'user', summary: 'Correct caption words from text review', actions: [{action_type: 'UPDATE_CAPTION_TEXT', target_ids: [item.id], parameters: {words: inputs.map(input => input.value)}, origin: 'user'}]}});
            await refresh(); status(`Saved caption correction · revision ${state.revision}`);
          } finally { busy = false; save.disabled = !!(track.locked || caption.locked); }
        });
        const help = document.createElement('p'); help.className = 'muted'; help.textContent = 'Spelling corrections preserve timing. Use the explicit timing editor below to insert, delete, split or merge words.';
        article.append(fields, save, help);
        const ordered = track.items.slice().sort((a, b) => a.timeline_start_us - b.timeline_start_us || a.item_id.localeCompare(b.item_id));
        article.append(alignmentEditor(caption, track, ordered[ordered.findIndex(i => i.item_id === caption.item_id) + 1]));
      }
      $('items').append(article);
    }
    if (!report.items.length) $('items').textContent = 'There are no enabled captions or Type layers in this edit.';
  }
  async function refresh() {
    const serial = ++generation;
    audition?.clear();
    clearPreview(); discardEdit(); state = null; $('items').replaceChildren(); $('track').replaceChildren(); delivery();
    status('Checking final text…');
    const next = await json('/api/project');
    const report = await json(`/api/captions/review?revision=${next.revision}&profile=${encodeURIComponent($('profile').value)}`);
    if (serial !== generation) return;
    state = next;
    $('voice-source-ids').replaceChildren();
    for (const track of state.canonical_timeline?.tracks || []) {
      if (track.kind !== 'audio' || track.muted) continue;
      for (const item of track.items) {
        if (!item.enabled || (item.audio?.role || item.properties?.role) !== 'voice' || item.properties?.loop) continue;
        const option = document.createElement('option'); option.value = item.item_id;
        const asset = state.canonical_timeline.media?.[item.media_id];
        option.textContent = `${asset?.resolver_uri?.split(/[\\/]/).pop() || 'Voice recording'} · ${(item.timeline_start_us/1e6).toFixed(2)}–${(item.timeline_end_us/1e6).toFixed(2)} s`;
        option.disabled = !!(track.locked || item.locked); $('voice-source-ids').append(option);
      }
    }
    designer?.bind(state);
    accessibility?.bind(state);
    deliveryPackage?.bind(state);
    sequenceReview?.bind(state);
    $('project-identity').textContent = state.project_name || 'Current edit';
    if (audition) audition.bind(state.revision);
    else $('output-audio').src = `/api/timeline/audio?revision=${state.revision}&role=mix`;
    for (const track of state.canonical_timeline?.tracks || []) {
      if (track.kind !== 'caption' || track.muted || !track.items.some(i => i.enabled !== false)) continue;
      const option = document.createElement('option'); option.value = track.track_id; option.textContent = track.name || track.track_id; $('track').append(option);
    }
    render(report); delivery(); status(`Revision ${state.revision} · review final words and warnings`);
  }
  function run(fn) { return async () => { try { await fn(); } catch (error) { status(`${error.message}. Refresh if the project changed.`); } }; }
  $('refresh').onclick = run(refresh); $('profile').onchange = run(refresh);
  for (const operation of ['undo', 'redo']) $(operation + '-project').onclick = run(async () => {
    if (busy || !state) return;
    busy = true;
    try { await json('/api/project/' + operation, {}); await refresh(); }
    finally { busy = false; }
  });
  $('preview').onclick = run(preview); $('track').onchange = () => { delivery(); deliveryPackage?.invalidate(); };
  $('generate-sequence').onclick = run(async () => {
    if (!state || sequenceJob || sequenceStarting) return;
    const voice = $('sequence-source').value === 'voice';
    const clipIds = voice ? Array.from($('voice-source-ids').selectedOptions, option => option.value) : null;
    if (voice && !clipIds.length) throw Error('Select the voice recording occurrences to caption.');
    sequenceStarting = true; $('generate-sequence').disabled = true;
    try {
      const result = await json('/api/transcribe', {scope: voice ? 'voice' : 'sequence', ...(voice ? {clip_ids:clipIds} : {}), model_size: $('sequence-model').value, language: $('sequence-language').value});
      sequenceJob = result.job_id; sessionStorage.setItem('neptune.caption-sequence-job', sequenceJob);
      $('cancel-sequence').hidden = false; await pollSequence();
    } finally { sequenceStarting = false; if (!sequenceJob) $('generate-sequence').disabled = false; }
  });
  $('sequence-source').onchange = () => {
    const voice = $('sequence-source').value === 'voice'; $('voice-source-picker').hidden = !voice;
    $('generate-sequence').textContent = voice ? 'Generate selected voice captions' : 'Generate full-edit captions';
  };
  $('cancel-sequence').onclick = run(async () => {
    if (!sequenceJob) return;
    await json(`/api/jobs/${encodeURIComponent(sequenceJob)}/cancel`, {});
    $('sequence-status').textContent = 'Cancellation requested; waiting for worker acknowledgement.';
  });
  $('discard-edit').onclick = discardEdit;
  $('apply-edit').onclick = run(async () => {
    if (busy || !editProposal || !state) return;
    if (editProposal.expected_revision !== state.revision) throw Error('Refresh and prepare this edit again.');
    busy = true; $('apply-edit').disabled = true;
    try { await json('/api/edit-plan/apply', {plan: editProposal}); await refresh(); status(`Caption edit saved · revision ${state.revision}`); }
    finally { busy = false; $('apply-edit').disabled = false; }
  });
  window.addEventListener('beforeunload', () => { audition?.clear(); clearPreview(); clearTimeout(sequenceTimer); });
  audition = window.NeptuneCaptionAudition?.create({audio: $('output-audio'), isCurrent: rev => state?.revision === rev,
    status: message => { $('audition-status').textContent = message; }});
  $('stop-audition').onclick = () => audition?.stop();
  designer = window.NeptuneCaptionDesign?.create({state: () => state, request: json, onApplied: refresh, status});
  accessibility = window.NeptuneCaptionAccessibility?.create({state: () => state, request: json, onApplied: refresh, status});
  deliveryPackage = window.NeptuneCaptionPackage?.create({state: () => state, request: json, status});
  sequenceReview = window.NeptuneCaptionSequenceReview?.create({state: () => state, request: json, onApplied: refresh,
    onPreview: async time => { $('time').value=(time/1e6).toFixed(6);await preview(); }, status});
  run(refresh)();
  if (sequenceJob) { $('generate-sequence').disabled = true; pollSequence(); }
})();
