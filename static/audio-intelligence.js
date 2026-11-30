(() => {
  const $ = id => document.getElementById(id);
  let state, proposed, proposedKind;
  const context = NeptuneEditorContext.create({editor:'audio',banner:$('editor-context'),returnLink:$('editor-return')});
  async function request(url, body) {
    if (body !== undefined) context.assertMutation();
    const response = await fetch(url, body === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json','X-Neptune-Revision':String(state.revision)},body:JSON.stringify(body)});
    const result = await response.json();
    if (!response.ok) throw Error(typeof result.error === 'string' ? result.error : JSON.stringify(result));
    return result;
  }
  const run = fn => async () => {
    const controls = [...document.querySelectorAll('button')].map(x => [x,x.disabled]); controls.forEach(([x]) => x.disabled = true);
    try { await fn(); } catch (error) { $('status').textContent = error.message + ' Refresh if the project changed elsewhere.'; }
    finally { controls.forEach(([x,disabled]) => x.disabled = disabled); $('apply').disabled = !proposed || !context.result.allowed; }
  };
  async function refresh(acknowledgeRevision = true) {
    state = await request('/api/project'); proposed = null; proposedKind = null; $('choices').replaceChildren();
    context.bind(state, {acknowledgeRevision});
    $('revision').textContent = `Revision ${state.revision}`;
    $('apply').disabled = true;
    const requestedOutputUs = context.context.output_us;
    $('preview').pause(); $('preview').src = `/api/timeline/audio?revision=${state.revision}&role=mix`;
    $('preview').onloadedmetadata = () => {
      if (requestedOutputUs !== undefined) $('preview').currentTime = requestedOutputUs / 1e6;
    };
    const mix = state.canonical_timeline?.project_settings?.audio_mix || {};
    $('lufs').value = mix.target_lufs ?? -16; $('peak').value = mix.true_peak_db ?? -1.5; $('normalize').checked = mix.normalize ?? true;
    renderLayers(); $('status').textContent = 'Project loaded. Every change remains undoable.';
  }
  async function action(action_type, parameters, target_ids = [], interval) {
    await request('/api/edit-action/apply', {expected_revision:state.revision, action:{action_type,origin:'user',parameters,target_ids,...(interval ? {interval} : {})}});
    await refresh();
  }
  function field(parent, title, value, type='number') {
    const label = document.createElement('label'); label.textContent = title;
    const input = document.createElement(type === 'textarea' ? 'textarea' : 'input');
    if (type !== 'textarea') { input.type = type; input.step = 'any'; }
    input.value = value; label.append(input); parent.append(label); return input;
  }
  function renderLayers() {
    const root = $('layers'); root.replaceChildren();
    const timeline = state.canonical_timeline;
    const policy = document.createElement('article'), policyTitle = document.createElement('strong'), policyNote = document.createElement('p'), musicOnly = document.createElement('button');
    policyTitle.textContent = 'Source audio routing';
    policyNote.textContent = 'Review a music-only plan to mute eligible camera-audio layers while keeping the selected music. Protected dialogue or ambiguous source layers block the plan. To retain dialogue or ambience, review and enable its individual layer; there is no bulk unmute.';
    musicOnly.id = 'musicOnlySourceAudio'; musicOnly.textContent = 'Review music-only source audio policy'; musicOnly.disabled = !context.result.allowed;
    musicOnly.onclick = run(async () => {
      proposed = null; proposedKind = null; $('apply').disabled = true; $('choices').replaceChildren();
      const result = await request('/api/audio/source-policy/plan', {expected_revision:state.revision, source_audio_policy:'music_only'});
      if (!result.plan || !Array.isArray(result.plan.actions)) throw Error('The source-audio plan was not returned. The project is unchanged.');
      proposed = result.plan; proposedKind = 'source_policy';
      const ids = result.muted_item_ids || [];
      $('summary').textContent = ids.length ? `Music-only plan will mute these source-audio layers: ${ids.join(', ')}. The selected music is retained. Review, then Apply.` : 'No eligible source-audio layers need muting. The selected music is retained.';
      $('decisions').textContent = JSON.stringify(result, null, 2);
      $('status').textContent = 'Source-audio plan ready for review. The project has not changed.';
    });
    policy.append(policyTitle, policyNote, musicOnly); root.append(policy);
    let layerCount = 0;
    for (const track of timeline?.tracks || []) for (const item of track.kind === 'audio' ? track.items : []) {
      layerCount += 1;
      const article = document.createElement('article'), title = document.createElement('strong');
      context.mark(article,{kind:'item',id:item.item_id,track_id:track.track_id});
      title.textContent = `${item.audio?.role || item.properties?.role || 'audio'} · ${timeline.media[item.media_id]?.resolver_uri || item.media_id} · ${item.item_id} · track ${track.track_id}${item.locked || track.locked ? ' · locked' : ''}`;
      article.append(title);
      if (!item.audio) {
        const note = document.createElement('p'); note.textContent = `${item.properties?.role || 'Unspecified'} audio layer · ${item.enabled === false ? 'disabled' : 'enabled'}${track.muted ? ' · track muted' : ''}. Change its enabled state without converting its source, timing or audio properties.`;
        const enabled = document.createElement('input'); enabled.type = 'checkbox'; enabled.checked = item.enabled !== false;
        enabled.id = `sourceAudioEnabled_${item.item_id}`;
        const label = document.createElement('label'); label.append(enabled, document.createTextNode(' Audio enabled'));
        const save = document.createElement('button'); save.textContent = 'Save audio enabled state'; save.dataset.audioItemId = item.item_id;
        enabled.disabled = save.disabled = item.locked || track.locked || !context.result.allowed;
        save.onclick = run(async () => action('UPDATE_AUDIO_ITEM', {enabled:enabled.checked}, [item.item_id]));
        article.append(note, label, save); root.append(article); continue;
      }
      const row = document.createElement('div'); row.className = 'row'; article.append(row);
      const gain = field(row,'Gain (dB)',item.audio.gain_db), start = field(row,'Timeline start (s)',item.timeline_start_us/1e6), end = field(row,'Timeline end (s)',item.timeline_end_us/1e6);
      const details = document.createElement('details'), summary = document.createElement('summary'); summary.textContent = 'Source, filters and automation'; details.append(summary); article.append(details);
      const sourceIn = field(details,'Source in (s)',item.source_in_us/1e6), sourceOut = field(details,'Source out (s)',item.source_out_us/1e6);
      const hp = field(details,'High-pass (Hz)',item.audio.highpass_hz), lp = field(details,'Low-pass (Hz; 0 disables)',item.audio.lowpass_hz), pan = field(details,'Pan (−1 left, +1 right)',item.audio.pan);
      const envelope = field(details,'Source envelope: [{"source_us": 0, "gain": 1}]',JSON.stringify(item.audio.envelope,null,2),'textarea');
      const enabled = document.createElement('input'); enabled.type = 'checkbox'; enabled.checked = item.enabled; const label = document.createElement('label'); label.append(enabled,document.createTextNode(' Layer enabled')); article.append(label);
      const save = document.createElement('button'); save.textContent = 'Save layer'; save.disabled = item.locked || track.locked || !context.result.allowed;
      save.onclick = run(async () => action('UPDATE_AUDIO_ITEM',{source_in_us:Math.round(Number(sourceIn.value)*1e6),source_out_us:Math.round(Number(sourceOut.value)*1e6),enabled:enabled.checked,audio:{gain_db:Number(gain.value),highpass_hz:Number(hp.value),lowpass_hz:Number(lp.value),pan:Number(pan.value),envelope:JSON.parse(envelope.value)}},[item.item_id],{start_us:Math.round(Number(start.value)*1e6),end_us:Math.round(Number(end.value)*1e6)}));
      article.append(save); root.append(article);
    }
    if (!layerCount) { const note = document.createElement('p'); note.textContent = 'No canonical audio layers yet.'; root.append(note); }
  }
  $('analyze').onclick = run(async () => {
    $('choices').replaceChildren(); $('status').textContent = 'Analyzing source sound, musical structure and edit opportunities…'; proposed = null; proposedKind = null;
    const result = await request('/api/audio-intelligence/plan',{expected_revision:state.revision,music_uri:$('music').value,rights:{status:$('rights').value,source:'Declared in Neptune Soundtrack'},usage:$('usage').value,energy:$('energy').value === '' ? null : Number($('energy').value),align_cuts:$('align').checked});
    proposed = result.plan; proposedKind = 'soundtrack'; $('decisions').textContent = JSON.stringify(result.report,null,2);
    const report = result.report;
    $('summary').textContent = proposed ? `${report.music.sections.length} acoustic sections; ${(report.source_audio || []).filter(x => x.decision !== 'omit').length} original-audio passages; ${(report.sound_design || []).filter(x => x.decision === 'accent').length} motivated accents. Review before applying.` : report.reason;
    $('status').textContent = proposed ? 'Plan ready for review.' : 'Planner abstained: ' + report.reason;
  });
  async function selectMusic(action) {
    proposed = null; proposedKind = null; $('choices').replaceChildren();
    $('status').textContent = 'Comparing eligible music against the picture, intent and original audio…';
    const result = await request('/api/audio-intelligence/select', {expected_revision:state.revision,intent:$('intent').value,
      platform:$('platform').value,region:$('region').value.trim().toUpperCase() || 'unspecified',action,usage:$('usage').value,
      energy:$('energy').value === '' ? null : Number($('energy').value)});
    $('decisions').textContent = JSON.stringify(result,null,2);
    $('summary').textContent = result.reason || result.alternative_limit;
    for (const choice of result.choices || []) {
      const card = document.createElement('article'), title = document.createElement('strong'), detail = document.createElement('p'), use = document.createElement('button');
      title.textContent = `${choice.title} · ${choice.direction}`;
      detail.textContent = `${choice.reasons.join('. ')}. Excerpt ${choice.excerpt.start.toFixed(2)}s. Currentness: ${choice.currentness.status}. Rights: ${choice.rights}.`;
      use.textContent = 'Review this direction'; use.disabled = !choice.plan;
      use.onclick = () => { proposed = choice.plan; proposedKind = 'soundtrack'; $('apply').disabled = !proposed || !context.result.allowed; $('summary').textContent = `Selected ${choice.title}. Apply to hear the editable mix; picture timing stays unchanged.`; };
      card.append(title,detail,use); $('choices').append(card);
    }
    $('status').textContent = result.currentness_notice || result.reason;
  }
  $('selectMusic').onclick = run(() => selectMusic('choose'));
  $('changeMusic').onclick = run(() => selectMusic('change_music'));
  $('differentMusic').onclick = run(() => selectMusic('different_direction'));
  $('currentMusic').onclick = run(() => selectMusic('more_current'));
  $('apply').onclick = run(async () => {
    if (!proposed) throw Error('Review an audio plan before applying it.');
    const sourcePolicy = proposedKind === 'source_policy';
    await request(sourcePolicy ? '/api/edit-plan/apply' : '/api/audio-intelligence/apply', {plan:proposed});
    await refresh(); $('status').textContent = sourcePolicy ? 'Source-audio changes saved. Individual layer states below are authoritative; listen to the complete mix.' : 'Soundtrack applied. Listen and refine the layers below.';
  });
  $('saveMix').onclick = run(async () => action('SET_AUDIO_MIX',{...(state.canonical_timeline?.project_settings?.audio_mix || {}),target_lufs:Number($('lufs').value),true_peak_db:Number($('peak').value),normalize:$('normalize').checked}));
  $('undo').onclick = run(async () => { await request('/api/project/undo',{}); await refresh(); });
  $('redo').onclick = run(async () => { await request('/api/project/redo',{}); await refresh(); });
  $('refresh').onclick = run(() => refresh());
  $('preview').addEventListener('timeupdate', () => {
    if ($('preview').readyState > 0) context.setOutputUs(Math.round($('preview').currentTime * 1e6));
  });
  run(async () => { await refresh(false); const assets = await request('/api/audio-intelligence/assets'); for (const uri of assets.music) { const option = document.createElement('option'); option.value = uri; option.textContent = uri.split('/').pop(); $('music').append(option); } })();
})();
