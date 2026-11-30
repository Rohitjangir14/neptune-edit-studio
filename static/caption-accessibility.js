(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  window.NeptuneCaptionAccessibility = {create({state, request, onApplied, status}) {
    let serial = 0, pending = null;
    function invalidate() { serial++; pending = null; $('annotation-proposal').hidden = true; }
    const run = fn => async () => { try { await fn(); } catch (error) { status(error.message); } };
    async function propose(body, button) {
      invalidate(); const generation = serial, revision = state()?.revision;
      if (!revision) throw Error('Refresh the project first.');
      button.disabled = true;
      try {
        const result = await request('/api/captions/annotation-plan', {...body, expected_revision: revision, profile: $('profile').value});
        if (generation !== serial || revision !== state()?.revision) return;
        pending = result.plan;
        const rows = result.presentation.filter(c => c.style_owner_id === result.target_id || c.sound_ids.includes(result.target_id));
        $('annotation-summary').textContent = result.plan.summary + '\n' + rows.map(c => `${(c.start_us / 1e6).toFixed(3)}–${(c.end_us / 1e6).toFixed(3)} s\n${c.text}`).join('\n\n') +
          result.text_review.issues.filter(i => (result.related_ids || [result.target_id]).includes(i.target_id)).map(i => '\n' + i.severity + ': ' + i.message).join('');
        $('annotation-proposal').hidden = false;
        $('annotation-status').textContent = 'Draft on the sidecar millisecond clock; video uses output frames. Other stale labels also need review before native preview/export.';
      } finally { button.disabled = false; }
    }
    function form(item = null, locked = false) {
      const root = document.createElement('fieldset'), legend = document.createElement('legend');
      root.className = 'caption-annotation-editor'; root.dataset.captionId = item?.item_id || 'add-sound';
      const annotation = item?.metadata?.caption_accessibility_v1;
      const sound = !item || annotation?.kind === 'sound_event' || item.metadata?.caption_kind === 'sound_event';
      legend.textContent = sound ? item ? 'Review sound cue' : 'Add reviewed sound cue' : 'Review speaker and language'; root.append(legend);
      const fields = {};
      function field(key, label, value, type = 'text') {
        const l = document.createElement('label'), input = document.createElement('input'); l.textContent = label + ' ';
        input.type = type; input.dataset.annotationField = key; input.value = value; input.disabled = locked;
        if (type === 'number') { input.min = '0'; input.step = '.001'; }
        input.setAttribute('aria-label', `${label} for ${item?.item_id || 'new sound cue'}`);
        l.append(input); root.append(l); fields[key] = input; return input;
      }
      if (sound) {
        field('text', 'Sound description', item?.text || '');
        field('start', 'Output start (seconds)', item ? item.timeline_start_us / 1e6 : '', 'number');
        field('end', 'Output end (seconds)', item ? item.timeline_end_us / 1e6 : '', 'number');
        const note = document.createElement('p'); note.textContent = 'Describe audio you heard. During dialogue, the sound line shares that phrase’s layout.'; root.append(note);
      } else field('speaker', 'Speaker label (optional)', annotation?.speaker || '');
      field('language', 'Declared language tag', annotation?.language || 'und');
      const hint = document.createElement('p'); hint.textContent = 'Use en, hi or hi-Latn, or und when unknown. This declares language; it does not translate or rewrite speech.'; root.append(hint);
      const confirmation = document.createElement('label'), checked = document.createElement('input'); checked.type = 'checkbox'; checked.disabled = locked;
      checked.dataset.annotationField = 'confirmed'; confirmation.append(checked, document.createTextNode(' I listened to the current output mix and checked this label and interval.')); root.append(confirmation);
      root.addEventListener('input', event => { invalidate(); if (event.target !== checked) checked.checked = false; });
      const button = document.createElement('button'); button.type = 'button'; button.textContent = 'Review audio annotation'; button.disabled = locked;
      button.onclick = run(async () => {
        if (!checked.checked) throw Error('Listen to the current mix and confirm the label before review.');
        const body = {operation: sound ? item ? 'edit_sound' : 'add_sound' : 'annotate_speech',
          language: fields.language.value.trim(), confirmed_against_audio: true};
        if (item) body.target_id = item.item_id;
        if (sound) {
          if (!fields.start.value.trim() || !fields.end.value.trim()) throw Error('Supply both explicit output times.');
          const a = Number(fields.start.value), b = Number(fields.end.value);
          if (!Number.isFinite(a) || !Number.isFinite(b) || a < 0 || b <= a) throw Error('Supply a positive sound interval.');
          Object.assign(body, {text: fields.text.value.trim(), start_us: Math.round(a * 1e6), end_us: Math.round(b * 1e6)});
        } else body.speaker = fields.speaker.value.trim() || null;
        await propose(body, button);
      }); root.append(button);
      if (item && !sound && annotation) {
        const clear = document.createElement('button'); clear.type = 'button'; clear.textContent = 'Review removal of speaker/language label'; clear.disabled = locked;
        clear.onclick = run(() => propose({operation: 'clear_speech', target_id: item.item_id}, clear)); root.append(clear);
      }
      return root;
    }
    $('annotation-discard').onclick = invalidate;
    $('annotation-apply').onclick = run(async () => {
      if (!pending || pending.expected_revision !== state()?.revision) throw Error('Refresh and review the annotation again.');
      const plan = pending; $('annotation-apply').disabled = true;
      try { await request('/api/edit-plan/apply', {plan}); await onApplied(); status('Reviewed audio annotation saved through project history.'); }
      finally { $('annotation-apply').disabled = false; }
    });
    return {invalidate, form, bind(current) {
      invalidate(); const track = current.canonical_timeline?.tracks.find(t => t.kind === 'caption');
      $('new-sound-editor').replaceChildren(form(null, !!(track?.locked || track?.muted)));
    }};
  }};
})();
