/* Real image evidence and explicit canonical apply; no model secrets or project JSON writes. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const api = '/api/creative-director';
  let capabilities, projectRevision, run, revealed = false, working = false, applied = false;
  let motionReceipt, motionGeneration = 0, pollTimer, operation = 0, runPollGeneration = 0;

  async function request(path, body) {
    const response = await fetch(path, body === undefined ? {cache: 'no-store'} : {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
    });
    let data;
    try { data = await response.json(); } catch (_) { throw Error(`Request failed: HTTP ${response.status}`); }
    if (!response.ok) {
      const reason = data.error || data.message || data.detail || `HTTP ${response.status}`;
      throw Error(typeof reason === 'string' ? reason : JSON.stringify(reason));
    }
    return data;
  }

  function error(message) { $('error').textContent = String(message); $('error').hidden = false; }
  function revision() { return run?.expected_revision ?? run?.revision ?? projectRevision; }
  function busy(value) {
    working = value;
    const unavailable = !run?.current_request || ['busy', 'cancel_requested', 'cancelled', 'interrupted', 'recovery_required'].includes(run?.status) || applied;
    const consentRequired = capabilities?.provider?.scope === 'external' && !run?.request?.external_media_permission;
    $('prepare').disabled = value || ![...$('target').options].some(x => !x.disabled);
    $('advance').disabled = value || !capabilities?.provider?.configured || !capabilities?.provider?.supports_images || unavailable || consentRequired;
    $('submit-response').disabled = value || unavailable;
    $('motion').disabled = value || run?.status !== 'ready_for_motion';
    $('cancel-run').disabled = !run || ['cancel_requested', 'cancelled', 'failed', 'interrupted', 'recovery_required'].includes(run.status) || applied;
    updateApply();
    updateChoice();
  }
  function action(fn) {
    return async event => {
      event?.preventDefault();
      if (working) return;
      const token = ++operation;
      $('error').hidden = true;
      busy(true);
      try { await fn(); } catch (e) { error(e.message); }
      finally { if (token === operation) busy(false); }
    };
  }
  function lines(id) {
    const values = $(id).value.split('\n').map(x => x.trim()).filter(Boolean);
    if (values.length > 12) throw Error('Use at most 12 preferences or constraints per run.');
    return values;
  }
  function json(value) { return JSON.stringify(value, null, 2); }
  function rows(packet) {
    if (!packet) return [];
    if (Array.isArray(packet.images)) return packet.images;
    return Array.isArray(packet.image_rows) ? packet.image_rows : [];
  }
  function safeUrl(value) {
    if (typeof value !== 'string' || !value.startsWith('/api/')) return null;
    const url = new URL(value, location.origin);
    return url.origin === location.origin ? url.href : null;
  }
  function picture(parent, row, label) {
    const url = safeUrl(row.url);
    if (!url) return;
    const figure = document.createElement('figure');
    const link = document.createElement('a'); link.href = url; link.target = '_blank'; link.rel = 'noopener';
    const img = document.createElement('img'); img.src = url; img.alt = label; img.loading = 'lazy';
    const caption = document.createElement('figcaption'); caption.textContent = label;
    const details = document.createElement('small');
    const stamp = Number.isFinite(row.source_us) ? `${(row.source_us / 1e6).toFixed(2)}s` : '';
    details.textContent = [stamp, row.width && row.height ? `${row.width} × ${row.height}` : '', row.id || ''].filter(Boolean).join(' · ');
    link.append(img); caption.append(details); figure.append(link, caption); parent.append(figure);
  }
  function providerStatus() {
    const p = capabilities?.provider;
    if (p?.configured) {
      $('provider-status').textContent = `Configured visual provider: ${p.provider_id || 'provider'} · ${p.model || 'model'} · ${p.scope || 'configured scope'}. Actual execution is recorded per run.`;
    } else {
      $('provider-status').textContent = 'No production visual provider is configured. Evidence and Neptune renders are available through explicitly recorded attached assistance; autonomous visual decisions require a capable provider.';
    }
    for (const [id, key] of [['max-candidates', 'max_candidates'], ['max-calls', 'max_model_calls'], ['max-revisions', 'max_revision_rounds']]) {
      const max = capabilities?.[key];
      if (Number.isFinite(max)) { $(id).max = max; $(id).value = Math.min(Number($(id).value), max); }
    }
  }
  async function refresh() {
    const [caps, targets] = await Promise.all([request(`${api}/capabilities`), request(`${api}/targets`)]);
    capabilities = caps; projectRevision = targets.revision; providerStatus();
    $('target-note').textContent = `${caps.scope || 'Each run reviews one existing SDR timeline shot'}. Trim the timeline in Studio if needed. Locked or manually protected content remains protected.`;
    const previous = $('target').value; $('target').replaceChildren();
    (targets.clips || []).forEach((clip, index) => {
      const option = document.createElement('option'); option.value = clip.clip_id;
      option.textContent = `Shot ${index + 1} · ${(clip.start_us / 1e6).toFixed(2)}–${(clip.end_us / 1e6).toFixed(2)}s${clip.protected ? ' · protected' : ''}`;
      option.disabled = Boolean(clip.protected); $('target').append(option);
    });
    if ([...$('target').options].some(x => x.value === previous && !x.disabled)) $('target').value = previous;
    else { const eligible = [...$('target').options].find(x => !x.disabled); if (eligible) $('target').value = eligible.value; }
    $('status').textContent = `Project revision ${projectRevision}${targets.clips?.length ? '' : ' · Import footage in Studio first.'}`;
    if (run && !applied && revision() !== projectRevision) error('This run belongs to an earlier project revision. Prepare a new review before applying.');
  }
  function drawCandidates() {
    const container = $('candidates'); container.replaceChildren();
    const candidates = run?.candidates || [];
    $('candidate-panel').hidden = !candidates.length;
    for (const candidate of candidates) {
      const article = document.createElement('article'); article.className = 'candidate';
      if (run.winner?.label === candidate.label) article.classList.add('selected');
      const heading = document.createElement('h3'); heading.textContent = revealed ? `${candidate.label} · ${candidate.name || candidate.kind}` : `Alternative ${candidate.label}`;
      article.append(heading);
      const images = document.createElement('div'); images.className = 'images';
      (candidate.images || []).forEach((row, index) => picture(images, row, `Alternative ${candidate.label} · frame ${index + 1}`));
      article.append(images);
      if (revealed) {
        const note = document.createElement('p'); note.className = 'muted'; note.textContent = `Treatment: ${candidate.kind}. Numeric alarms are technical evidence, not an attractiveness score.`; article.append(note);
        if (candidate.audit) { const pre = document.createElement('pre'); pre.textContent = json(candidate.audit); article.append(pre); }
      }
      container.append(article);
    }
    const winner = run?.winner; $('winner').hidden = !winner;
    $('winner').replaceChildren();
    if (winner) {
      const title = document.createElement('strong');
      title.textContent = winner.outcome === 'uncertain' ? 'Human judgment required' : winner.outcome === 'preserve' ? `Preserve · ${winner.label}` : `Selected · ${winner.label}`;
      const rationale = document.createElement('p'); rationale.textContent = winner.rationale;
      const confidence = document.createElement('small'); confidence.textContent = `Reported confidence: ${winner.confidence}. This is a reviewer's uncertainty, not an objective beauty score.`;
      $('winner').append(title, rationale, confidence);
    }
    $('human-choice').hidden = run?.status !== 'needs_human_review';
    const selectedChoice = $('choice-label').value; $('choice-label').replaceChildren();
    const placeholder = document.createElement('option'); placeholder.value = ''; placeholder.textContent = 'Choose after inspecting the actual alternatives'; placeholder.disabled = true; $('choice-label').append(placeholder);
    for (const candidate of candidates) {
      const alarms = (candidate.audit?.samples || []).flatMap(x => x.alarms || []);
      const option = document.createElement('option'); option.value = candidate.label;
      option.textContent = `${revealed ? `${candidate.label} · ${candidate.name || candidate.kind}` : `Alternative ${candidate.label}`}${alarms.length ? ' · technical review required' : ''}`;
      option.disabled = Boolean(alarms.length); $('choice-label').append(option);
    }
    if ([...$('choice-label').options].some(x => x.value === selectedChoice && !x.disabled)) $('choice-label').value = selectedChoice;
    else $('choice-label').value = '';
    updateChoice();
    $('decision-details').textContent = json({winner: run?.winner, critiques: run?.critiques, provenance: run?.provenance, receipts: run?.receipts, calls: run?.calls, revision_rounds: run?.revision_rounds});
    $('reveal').textContent = revealed ? 'Hide treatment names and measurements' : 'Reveal treatment names and measurements';
    $('reveal').setAttribute('aria-pressed', String(revealed));
  }
  function isStill() { return Boolean(run?.evidence?.still); }
  function drawRun() {
    if (!run) return;
    $('run-panel').hidden = false; $('run-id').value = run.id;
    const current = run.current_request;
    $('run-description').textContent = `Run ${run.id} · revision ${revision()} · ${run.status}${current?.stage ? ` · awaiting ${current.stage}` : ''}`;
    if (['cancel_requested', 'cancelled', 'interrupted', 'recovery_required', 'failed'].includes(run.status)) {
      $('status').textContent = `Run ${String(run.status).replaceAll('_', ' ')}${run.status === 'cancel_requested' ? ' · waiting for worker acknowledgement' : ''}${run.error?.message ? ' · ' + run.error.message : ''}.`;
    }
    if (run.error) error(typeof run.error === 'string' ? run.error : json(run.error));
    $('packet-images').replaceChildren();
    rows(current?.packet || run.packet).forEach((row, index) => picture($('packet-images'), row, `Visual evidence ${index + 1}`));
    $('request-details').textContent = json(current || run.packet || {});
    $('response-schema').textContent = json(current?.schema || {});
    $('advance-note').textContent = !capabilities?.provider?.configured ? 'Attached review is available below. No automatic model review is represented by this workflow until a provider is configured.' : capabilities.provider.scope === 'external' && !run.request?.external_media_permission ? 'This run has no external media permission. Prepare a new run with permission to use the configured external provider, or use attached assistance.' : 'The next step uses the configured provider within this run’s permission and call limits.';
    drawCandidates();
    const canFinish = run.status === 'ready_for_motion' && run.winner && run.winner.outcome !== 'uncertain';
    $('finish-panel').hidden = !canFinish;
    $('motion').hidden = isStill(); $('motion-label').hidden = isStill();
    $('finish-note').textContent = isStill() ? 'Review the selected still and its actual visual findings before applying.' : 'Render and watch the complete selected result. Still-image judgments cannot certify temporal consistency.';
    busy(working);
    schedulePoll();
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    if (!run || !/running|rendering|processing|busy|cancel_requested/.test(run.status || '')) return;
    const id = run.id, token = runPollGeneration;
    pollTimer = setTimeout(async () => {
      try {
        const value = await request(`${api}/runs/${encodeURIComponent(id)}`);
        if (id !== run?.id || token !== runPollGeneration) return;
        if (value.id !== id) throw Error('Director status returned a different run identity.');
        run = value; drawRun();
      }
      catch (e) { if (id === run?.id && token === runPollGeneration) error(e.message); }
    }, 1000);
  }
  async function loadRun(id) {
    clearTimeout(pollTimer); runPollGeneration++; motionGeneration++; motionReceipt = null; applied = false;
    $('motion-seen').checked = false; $('motion-video').hidden = true; $('motion-video').removeAttribute('src'); $('motion-status').textContent = '';
    $('assessment').value = ''; $('choice-assessment').value = ''; $('choice-seen').checked = false; $('choice-label').replaceChildren();
    run = await request(`${api}/runs/${encodeURIComponent(id)}`); revealed = false;
    const brief = run.request?.brief;
    if (brief) {
      $('brief').value = brief.text || ''; $('freedom').value = brief.freedom || 'open';
      $('music').value = brief.music_context || ''; $('preferences').value = (brief.preferences || []).join('\n');
      $('constraints').value = (brief.constraints || []).join('\n');
    }
    history.replaceState(null, '', `${location.pathname}?run=${encodeURIComponent(run.id)}`); drawRun();
  }
  function updateApply() {
    const valid = run?.status === 'ready_for_motion' && run?.winner && run.winner.outcome !== 'uncertain' && revision() === projectRevision;
    const reviewed = isStill() || Boolean(motionReceipt && $('motion-seen').checked);
    $('apply').disabled = working || applied || !valid || !reviewed || $('assessment').value.trim().length < 30 || !$('human-name').value.trim();
  }
  function updateChoice() {
    const eligible = [...$('choice-label').options].some(x => x.value === $('choice-label').value && !x.disabled);
    $('choose').disabled = working || run?.status !== 'needs_human_review' || revision() !== projectRevision || !eligible || !$('choice-seen').checked || $('choice-assessment').value.trim().length < 30 || !$('choice-name').value.trim();
  }

  $('brief-form').onsubmit = action(async () => {
    if (!$('brief-form').reportValidity()) return;
    run = await request(`${api}/runs`, {
      expected_revision: projectRevision, clip_id: $('target').value,
      brief: {text: $('brief').value.trim(), freedom: $('freedom').value, music_context: $('music').value.trim(), preferences: lines('preferences'), constraints: lines('constraints')},
      external_media_permission: $('external-permission').checked,
      max_candidates: Number($('max-candidates').value), max_model_calls: Number($('max-calls').value), max_revision_rounds: Number($('max-revisions').value)
    });
    await loadRun(run.id); $('status').textContent = 'Visual review prepared. No project change has been applied.';
  });
  $('refresh').onclick = action(refresh);
  $('load-run').onclick = action(async () => { const id = $('run-id').value.trim(); if (!id) throw Error('Enter a run ID.'); await loadRun(id); });
  $('refresh-run').onclick = action(async () => { if (run) { run = await request(`${api}/runs/${encodeURIComponent(run.id)}`); drawRun(); } });
  $('cancel-run').onclick = async () => {
    if (!run || ['cancel_requested', 'cancelled', 'failed', 'interrupted', 'recovery_required'].includes(run.status) || applied) return;
    const token = ++operation;
    motionGeneration++; runPollGeneration++; clearTimeout(pollTimer); busy(true); $('cancel-run').disabled = true;
    try {
      run = await request(`${api}/runs/${encodeURIComponent(run.id)}/cancel`, {expected_revision: revision()});
      motionReceipt = null; $('motion-seen').checked = false; $('motion-video').hidden = true;
      $('motion-video').removeAttribute('src'); drawRun();
      $('status').textContent = `Run ${String(run.status).replaceAll('_', ' ')}.${run.status === 'cancel_requested' ? ' Waiting for worker acknowledgement.' : ''}`;
    } catch (e) { error(e.message); }
    finally { if (token === operation) busy(false); }
  };
  $('advance').onclick = action(async () => {
    await request(`${api}/runs/${encodeURIComponent(run.id)}/advance`, {expected_revision: revision()});
    run = await request(`${api}/runs/${encodeURIComponent(run.id)}`); drawRun();
  });
  $('submit-response').onclick = action(async () => {
    const name = $('actor-name').value.trim(); if (!name) throw Error('Identify the person or attached agent who inspected the pixels.');
    let response; try { response = JSON.parse($('response').value); } catch (_) { throw Error('The assisted response must be valid JSON matching the displayed schema.'); }
    await request(`${api}/runs/${encodeURIComponent(run.id)}/submit`, {expected_revision: revision(), actor: {kind: $('actor-kind').value, name}, response});
    $('response').value = ''; await loadRun(run.id);
  });
  $('reveal').onclick = () => { revealed = !revealed; drawCandidates(); };
  for (const id of ['choice-label', 'choice-seen', 'choice-assessment', 'choice-name']) $(id).addEventListener('input', updateChoice);
  $('choose').onclick = action(async () => {
    const name = $('choice-name').value.trim(), assessment = $('choice-assessment').value.trim();
    if (!name || assessment.length < 30 || !$('choice-seen').checked) throw Error('Inspect the actual images and record a substantive human assessment before selecting.');
    await request(`${api}/runs/${encodeURIComponent(run.id)}/choose`, {expected_revision: revision(), label: $('choice-label').value, actor: {kind: 'human', name}, assessment});
    await loadRun(run.id); $('human-name').value = name;
    $('status').textContent = 'Human choice recorded. Full motion review is still required for video.';
  });
  $('motion').onclick = action(async () => {
    motionReceipt = null; $('motion-seen').checked = false; updateApply();
    const generation = ++motionGeneration;
    $('motion-status').textContent = 'Rendering the selected unapplied motion review…';
    await request(`${api}/runs/${encodeURIComponent(run.id)}/motion`, {expected_revision: revision()});
    while (generation === motionGeneration) {
      const status = await request(`${api}/runs/${encodeURIComponent(run.id)}/motion`);
      if (['failed', 'cancelled', 'stale', 'interrupted', 'recovery_required'].includes(status.phase || status.status)) throw Error(status.error || status.phase || status.status);
      if (status.phase === 'cancel_requested') $('motion-status').textContent = 'Cancellation requested · waiting for worker acknowledgement.';
      if (status.receipt && status.phase === 'completed') {
        motionReceipt = status.receipt; $('motion-video').src = `${api}/runs/${encodeURIComponent(run.id)}/motion/video`;
        $('motion-video').hidden = false; $('motion-status').textContent = 'Watch the full review, then record your human assessment.'; break;
      }
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
  });
  for (const id of ['motion-seen', 'assessment', 'human-name']) $(id).addEventListener('input', updateApply);
  $('apply').onclick = action(async () => {
    const assessment = $('assessment').value.trim(), name = $('human-name').value.trim();
    if (!name || assessment.length < 30 || (!isStill() && (!motionReceipt || !$('motion-seen').checked))) throw Error('Complete the visual and motion review before applying.');
    const result = await request(`${api}/runs/${encodeURIComponent(run.id)}/plan`, {
      expected_revision: revision(), full_motion_reviewed: !isStill(),
      motion_receipt_sha256: isStill() ? null : motionReceipt.receipt_sha256,
      assessment, actor: {kind: 'human', name}
    });
    if (!result.plan || !Array.isArray(result.plan.actions)) throw Error('No canonical review plan was returned. The project was not changed.');
    if (result.plan?.actions?.length) {
      await request('/api/edit-plan/apply', {plan: result.plan});
      $('status').textContent = 'Reviewed editable result applied. Open Editable color controls to adjust it or undo.';
    } else $('status').textContent = 'Reviewed choice retained. No project mutation was needed.';
    applied = true;
    const message = $('status').textContent;
    await refresh();
    $('status').textContent = message;
  });
  action(async () => { await refresh(); const id = new URLSearchParams(location.search).get('run'); if (id) await loadRun(id); })();
})();
