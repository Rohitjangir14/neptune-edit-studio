(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const rgb = value => [1, 3, 5].map(index => parseInt(value.slice(index, index + 2), 16));
  const hex = value => '#' + value.map(c => c.toString(16).padStart(2, '0')).join('');
  const sizes = {clean_professional: .043, expressive_creator: .049, cinematic_minimal: .035};
  window.NeptuneCaptionDesign = {create({state, request, onApplied, status}) {
    let pending = null, serial = 0, image = null, brands = {};
    function invalidate() {
      serial++; pending = null; $('design-proposal').hidden = true; $('design-frame').hidden = true;
      if (image) URL.revokeObjectURL(image); image = null;
    }
    const run = fn => async () => { try { await fn(); } catch (error) { status(error.message); } };
    function readBrand() {
      return {name: $('design-brand-name').value, caption_font: $('design-font').value, display_font: $('design-display-font').value,
        foreground: rgb($('design-foreground').value), accent: rgb($('design-accent').value), background: rgb($('design-background').value)};
    }
    function loadBrand(brand) {
      $('design-brand-name').value = brand.name; $('design-font').value = brand.caption_font; $('design-display-font').value = brand.display_font;
      for (const key of ['foreground', 'accent', 'background']) $('design-' + key).value = hex(brand[key]);
    }
    function loadDesign(design) {
      $('design-mode').value = design.mode; $('design-size').value = design.size; $('design-intensity').value = design.intensity;
      loadBrand(design.brand);
      if($('design-motion')){$('design-motion').value=design.motion?.kind||'';$('design-motion-support').value=design.motion?.support||'none';$('design-motion-reduced').checked=!!design.motion?.reduced_motion;}
      for (const [prefix, box] of [['box', design.box], ['safe', design.safe_box]]) for (const key of ['x', 'y', 'width', 'height']) $('design-' + prefix + '-' + key).value = box[key];
    }
    function readRequest() {
      const current = state(); if (!current) throw Error('Refresh the project first.');
      const one = $('design-scope').value === 'one';
      const design = {version: 'caption-design-v1', mode: $('design-mode').value, brand: readBrand(), intensity: Number($('design-intensity').value),
        size: Number($('design-size').value), manual_layout: one, safe_profile: 'customer-review-v1'};
      for (const [key, prefix] of [['box', 'box'], ['safe_box', 'safe']]) design[key] = Object.fromEntries(['x', 'y', 'width', 'height'].map(k => [k, Number($('design-' + prefix + '-' + k).value)]));
      const emphasis = {};
      const motion=$('design-motion')?.value;
      if(motion)design.motion={version:'caption-motion-v1',kind:motion,support:$('design-motion-support').value,reduced_motion:$('design-motion-reduced').checked,words_sha256:null};
      if (!motion && design.mode === 'expressive_creator') for (const select of document.querySelectorAll('[data-caption-emphasis]')) {
        if (select.value !== '' && (!one || select.dataset.captionEmphasis === $('design-target').value)) emphasis[select.dataset.captionEmphasis] = Number(select.value);
      }
      return {expected_revision: current.revision, design, emphasis,
        preserve_manual_layout: !one && $('design-preserve-layout').checked, save_defaults: !one && $('design-save-defaults').checked,
        save_brand: $('design-save-brand').checked, caption_ids: one ? [$('design-target').value] : null,
        time_us: Math.round(Number($('design-time').value) * 1e6)};
    }
    function scopeChanged() {
      invalidate(); const current = state(), one = $('design-scope').value === 'one';
      $('design-target').disabled = !one; $('design-preserve-layout').disabled = one; $('design-save-defaults').disabled = one;
      $('design-save-defaults').checked = !one; $('design-save-brand').checked = !one;
      if (one) {
        const item = current?.canonical_timeline?.tracks.find(t => t.kind === 'caption')?.items.find(i => i.item_id === $('design-target').value);
        if (item?.style?.caption_design_v1) loadDesign(item.style.caption_design_v1);
        if (item) $('design-time').value = (item.timeline_start_us + Math.min(200000, (item.timeline_end_us - item.timeline_start_us) / 2)) / 1e6;
      }
    }
    $('caption-design-controls').addEventListener('input', event => {
      if (!['design-apply', 'design-discard'].includes(event.target.id)) invalidate();
    });
    $('design-mode').onchange = () => { $('design-size').value = sizes[$('design-mode').value]; invalidate(); };
    $('design-scope').onchange = scopeChanged; $('design-target').onchange = scopeChanged;
    $('design-saved-brand').onchange = () => { if (brands[$('design-saved-brand').value]) { loadBrand(brands[$('design-saved-brand').value]); invalidate(); } };
    $('design-review').onclick = run(async () => {
      invalidate(); const identity = serial, body = readRequest(); $('design-review').disabled = true;
      try {
        const result = await request('/api/captions/design/plan', body);
        const response = await fetch('/api/captions/design/preview', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Neptune-Revision': String(body.expected_revision)}, body: JSON.stringify(body)});
        if (!response.ok) { const error = await response.json(); throw Error(error.error?.message || error.error || 'Design preview failed'); }
        const blob = await response.blob();
        if (identity !== serial || state()?.revision !== body.expected_revision) return;
        image = URL.createObjectURL(blob); $('design-frame').src = image; $('design-frame').hidden = false;
        pending = result.plan; $('design-proposal').hidden = false;
        $('design-summary').textContent = result.plan.summary + `\nSkipped locked/muted/disabled: ${result.skipped_ids.join(', ') || 'none'}` +
          result.text_review.issues.map(issue => `\n${issue.severity}: ${issue.target_id}: ${issue.message}`).join('');
        $('design-status').textContent = 'Native draft preview · nothing saved yet'; $('design-apply').disabled = !pending.actions.length;
      } finally { $('design-review').disabled = false; }
    });
    $('design-apply').onclick = run(async () => {
      if (!pending || pending.expected_revision !== state()?.revision) throw Error('Refresh and preview the design again.');
      $('design-apply').disabled = true;
      try { await request('/api/edit-plan/apply', {plan: pending}); await onApplied(); status('Caption design saved through project history.'); }
      finally { $('design-apply').disabled = false; }
    });
    $('design-discard').onclick = invalidate;
    $('design-export-brand').onclick = run(async () => {
      const blob = new Blob([JSON.stringify({version: 'neptune-caption-brand-v1', brand: readBrand()}, null, 2)], {type: 'application/json'});
      const url = URL.createObjectURL(blob), link = document.createElement('a'); link.href = url; link.download = 'neptune-caption-brand.json'; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
    $('design-import-brand').onclick = run(async () => {
      const data = JSON.parse($('design-import-json').value);
      const fields = ['name', 'caption_font', 'display_font', 'foreground', 'accent', 'background'];
      if (data.version !== 'neptune-caption-brand-v1' || Object.keys(data).some(k => !['version', 'brand'].includes(k)) || !data.brand || Object.keys(data.brand).sort().join() !== fields.sort().join()) throw Error('Use a downloaded Neptune caption-brand JSON file.');
      loadBrand(data.brand); invalidate(); status('Brand loaded into controls. Preview and apply to save it.');
    });
    return {invalidate, bind(current) {
      invalidate(); brands = current.canonical_timeline?.project_settings?.caption_brands_v1 || {};
      $('design-saved-brand').replaceChildren(new Option('Choose a saved project brand', ''));
      for (const name of Object.keys(brands)) $('design-saved-brand').add(new Option(name, name));
      const defaults = current.canonical_timeline?.project_settings?.caption_design_v1;
      if (defaults) loadDesign(defaults);
      const items = current.canonical_timeline?.tracks.find(t => t.kind === 'caption')?.items || [];
      const selected = $('design-target').value;
      $('design-target').replaceChildren();
      for (const item of items) $('design-target').add(new Option(`${(item.timeline_start_us / 1e6).toFixed(2)}s · ${item.text.slice(0, 60)}`, item.item_id));
      if (items.some(item => item.item_id === selected)) $('design-target').value = selected;
      $('design-target').disabled = $('design-scope').value !== 'one';
      if (items.length) $('design-time').value = (items[0].timeline_start_us + Math.min(200000, (items[0].timeline_end_us - items[0].timeline_start_us) / 2)) / 1e6;
      if ($('design-scope').value === 'one') scopeChanged();
    }, emphasisControl(item) {
      const label = document.createElement('label'); label.textContent = 'Emphasis word (Expressive mode) ';
      const select = document.createElement('select'); select.dataset.captionEmphasis = item.item_id; select.setAttribute('aria-label', `Emphasis word for ${item.item_id}`);
      select.add(new Option('None · keep phrase neutral', ''));
      item.words.forEach((word, i) => select.add(new Option(`${i + 1}: ${word.word}`, String(i))));
      const saved = item.style?.caption_design_v1?.emphasis_word;
      if (saved !== null && saved !== undefined && saved < item.words.length) select.value = String(saved);
      select.disabled = !!item.locked; select.onchange = invalidate; label.append(select); return label;
    }};
  }};
})();
