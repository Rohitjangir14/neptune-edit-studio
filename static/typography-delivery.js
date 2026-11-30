/* Reviewed scene-specific words, native drafts and the existing canonical writer. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  window.NeptuneTypographyDelivery = {create({state, request, onApplied, status, assertMutation = () => {}, currentBrief = () => null}) {
    let serial = 0, gallery = null, selected = null, pending = null, image = null, motion = null;
    const audition = window.NeptuneCaptionAudition?.create({audio: $('delivery-audio'),
      isCurrent: revision => revision === state()?.revision && gallery?.revision === revision,
      status: message => {$('delivery-audio-status').textContent = message;}});
    const run = fn => async () => {try {await fn();} catch(error) {status(error.message);}};
    function invalidateDraft() {
      serial++; pending = null; audition?.stop(); motion?.invalidate();
      $('delivery-confirm').checked = false; $('delivery-apply').disabled = true;
      $('delivery-frame').hidden = true;
      if (image) URL.revokeObjectURL(image); image = null;
    }
    function bind() {
      invalidateDraft(); audition?.clear(); gallery = null; selected = null;
      $('delivery-options').replaceChildren(); $('delivery-choice').hidden = true;
      $('delivery-intent').textContent = 'Prepare a scene review, then compare the words and their presentation here.';
    }
    function choose(option) {
      invalidateDraft(); selected = option; $('delivery-choice').hidden = false;
      $('delivery-words').value = option.text; $('delivery-words').readOnly = !option.can_rewrite;
      $('delivery-copy-confirm').checked = false;
      $('delivery-copy-label').hidden = !option.can_rewrite;
      $('delivery-time').value = ((option.start_us + option.end_us) / 2e6).toFixed(6);
      motion?.bind(option);
      $('delivery-selection').textContent = option.is_omission ? 'Keep the picture and sound without adding words.' : option.idea;
      $('delivery-listen').disabled = false;
      $('delivery-confirm-label').textContent = option.is_omission ? ' I chose to leave this moment without added text.' : ' I reviewed these words and the native draft at this time.';
      $('delivery-selection').focus();
      status('Choice ready. Preview it before adding it to the timeline.');
    }
    function show(result) {
      gallery = result; selected = null; $('delivery-choice').hidden = true;
      $('delivery-intent').textContent = `${result.intent.desired_feeling} · ${result.intent.scene_reading}\nMusic: ${result.intent.music_relationship}`;
      $('delivery-options').replaceChildren(); audition?.bind(result.revision);
      for (const option of result.options) {
        const card = document.createElement('article'), title = document.createElement('h3'), words = document.createElement('p');
        title.textContent = option.is_omission ? 'Let the picture speak' : option.idea;
        words.textContent = option.text || 'No added text'; words.className = 'delivery-copy'; card.append(title, words);
        const note = document.createElement('p'); note.textContent = [option.feeling, option.tradeoff, option.available ? '' : option.reason].filter(Boolean).join(' '); card.append(note);
        const strip = document.createElement('div'); strip.className = 'delivery-strip';
        for (const sample of option.images) {
          const figure = document.createElement('figure'), frame = document.createElement('img'), label = document.createElement('figcaption');
          frame.src = sample.url; frame.loading = 'lazy'; frame.alt = `${option.is_omission ? 'Picture without added text' : option.text} · ${sample.phase || sample.label || 'sample'} at ${(sample.time_us / 1e6).toFixed(2)} seconds`;
          label.textContent = `${sample.phase || sample.label || 'Sample'} · ${(sample.time_us / 1e6).toFixed(2)} s`;
          figure.append(frame, label); strip.append(figure);
        }
        card.append(strip); const button = document.createElement('button');
        button.textContent = option.is_omission ? 'Choose no added text' : 'Choose these words'; button.disabled = !option.available;
        button.setAttribute('aria-label', option.is_omission ? 'Choose no added text' : `Choose these words: ${option.text}`);
        button.onclick = () => choose(option); card.append(button); $('delivery-options').append(card);
      }
      status('Compare the words, presentation and no-text option. Original creative words can be rewritten after choosing.');
    }
    async function load(job, id, briefId = null) {
      bind(); const generation = serial, revision = state()?.revision;
      if (![job, id].every(value => /^[a-f0-9]{64}$/.test(value))) throw Error('Invalid creative delivery identity.');
      const result = await request(`/api/typography/jobs/${job}/deliveries/${id}`);
      if (generation !== serial || state()?.revision !== revision) return;
      if (result.revision !== revision) throw Error('Refresh the changed project before choosing words.');
      if (briefId && result.brief_id !== briefId) throw Error('These creative choices answer a different brief.');
      show(result);
    }
    function body() {
      assertMutation();
      if (!gallery || !selected || state()?.revision !== gallery.revision) throw Error('Load a current scene review and choose its words first.');
      const time = Number($('delivery-time').value);
      if (!Number.isFinite(time) || time < selected.start_us / 1e6 || time >= selected.end_us / 1e6) throw Error('Choose a preview time inside this text window.');
      const result = {expected_revision: gallery.revision, job_id: gallery.job_id, delivery_id: gallery.delivery_id,
        alternative_id: selected.id, time_us: Math.round(time * 1e6)};
      if ($('delivery-words').value !== selected.text) {
        if (!selected.can_rewrite || !$('delivery-copy-confirm').checked) throw Error('Confirm your original wording before previewing the rewrite.');
        result.replacement_text = $('delivery-words').value; result.copy_confirmed = true;
      }
      return result;
    }
    $('delivery-publish').onclick = run(async () => {
      invalidateDraft(); const generation = serial, revision = state()?.revision;
      const briefId = currentBrief()?.brief_id;
      const result = await request('/api/typography/delivery/publish', {expected_revision: revision,...(briefId ? {brief_id:briefId} : {}),
        review: JSON.parse($('review').value), intent: {treatment: $('delivery-treatment').value,
          desired_feeling: $('delivery-feeling').value, scene_reading: $('delivery-scene').value,
          music_relationship: $('delivery-music').value}});
      if (generation !== serial || state()?.revision !== revision) return;
      show(result);
    });
    $('delivery-preview').onclick = run(async () => {
      invalidateDraft(); const generation = serial, chosen = body();
      status('Checking this choice and preparing its preview…');
      let planHash;
      if (selected.is_omission) {
        const result = await request('/api/typography/delivery/plan', chosen);
        if (generation !== serial || state()?.revision !== chosen.expected_revision) return;
        if (!result.omitted) throw Error('No-text choice changed. Review it again.');
        planHash = result.plan_sha256;
      } else {
        const response = await fetch('/api/typography/delivery/preview', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Neptune-Revision': String(chosen.expected_revision)}, body: JSON.stringify(chosen)});
        if (!response.ok) {const error = await response.json(); throw Error(error.error || 'Native draft could not load.');}
        if (generation !== serial || state()?.revision !== chosen.expected_revision) return;
        planHash = response.headers.get('X-Neptune-Delivery-Plan');
        if (!/^[a-f0-9]{64}$/.test(planHash) || response.headers.get('X-Neptune-Creative-Delivery') !== chosen.delivery_id) throw Error('Draft changed. Preview again.');
        const blob = await response.blob();
        if (generation !== serial || state()?.revision !== chosen.expected_revision) return;
        image = URL.createObjectURL(blob); $('delivery-frame').src = image; $('delivery-frame').hidden = false;
      }
      pending = {body: chosen, hash: planHash};
      status(selected.is_omission ? 'No-text choice ready; this leaves the timeline unchanged.' : 'Native draft ready. Check the words, listen to the saved mix and review the presentation. This still frame does not qualify continuous motion or musical sync.');
    });
    $('delivery-confirm').onchange = () => {$('delivery-apply').disabled = !(pending && $('delivery-confirm').checked);};
    $('delivery-apply').onclick = run(async () => {
      const chosen = pending;
      if (!chosen || !$('delivery-confirm').checked || state()?.revision !== chosen.body.expected_revision || JSON.stringify(body()) !== JSON.stringify(chosen.body)) throw Error('Preview and confirm the current words first.');
      invalidateDraft();
      const result = await request('/api/typography/delivery/apply', {...chosen.body, expected_plan_sha256: chosen.hash});
      await onApplied(); status(result.status === 'omitted' ? 'No added text chosen. Timeline unchanged.' : 'Chosen creative words and presentation saved as editable Type.');
    });
    $('delivery-listen').onclick = run(async () => {if (!selected || !gallery) throw Error('Choose words first.'); await audition?.listen(selected.start_us, selected.end_us, 'Creative text window');});
    $('delivery-stop').onclick = () => audition?.stop();
    motion = window.NeptuneTypographyMotion?.create({state,request,readChoice:body,onStarting:invalidateDraft,
      onReady:(chosen,hash)=>{pending={body:chosen,hash};$('delivery-confirm').checked=false;$('delivery-apply').disabled=true;},status});
    for (const id of ['delivery-words', 'delivery-time', 'delivery-copy-confirm']) $(id).addEventListener('input', invalidateDraft);
    return {bind, load, invalidate: invalidateDraft};
  }};
})();
