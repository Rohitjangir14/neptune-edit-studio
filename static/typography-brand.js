(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  window.NeptuneTypographyBrand = {create({state, request, onApplied, status}) {
    let serial = 0, bindSerial = 0, pending = null, image = null, brands = [], targets = [];
    function invalidate() {
      serial++; pending = null; $('type-brand-proposal').hidden = true;
      $('type-brand-apply').disabled = true; $('type-brand-confirm').checked = false;
      $('type-brand-frame').hidden = true;
      if (image) URL.revokeObjectURL(image); image = null;
    }
    const run = fn => async () => {try {await fn();} catch(error) {status(error.message);}};
    function read() {
      const current = state();
      const selected = brands.find(row => row.brand.name === $('type-brand-name').value);
      if (!current || !selected) throw Error('Save a caption brand and refresh first.');
      const time = Number($('type-brand-time').value);
      if (!Number.isFinite(time) || time < 0) throw Error('Choose a valid output preview time.');
      const selectedIds = targets.filter(row => row.input.checked).map(row => row.id);
      if (!selectedIds.length || selectedIds.length > 20) throw Error('Select between one and 20 enabled Type layers.');
      return {expected_revision: current.revision, brand_name: selected.brand.name,
        expected_brand_sha256: selected.sha256, target_ids: selectedIds,
        font_role: $('type-brand-font-role').value, ink: $('type-brand-ink').value,
        paragraphs: $('type-brand-paragraphs').checked ? 'use_brand' : 'preserve_custom',
        supports: $('type-brand-supports').checked ? 'use_brand' : 'preserve_custom', time_us: Math.round(time * 1e6)};
    }
    async function bind(current) {
      invalidate(); const generation = ++bindSerial; brands = []; targets = [];
      $('type-brand-targets').replaceChildren(); $('type-brand-name').replaceChildren();
      $('type-brand-plan').disabled = true;
      try {
        const packet = await request('/api/typography/brands');
        if (generation !== bindSerial || state()?.revision !== current.revision) return;
        if (packet.revision !== current.revision) throw Error('Project changed; refresh before choosing a brand.');
        brands = packet.brands; targets = [];
        for (const row of brands) {
          const option = document.createElement('option'); option.value = row.brand.name; option.textContent = row.brand.name;
          $('type-brand-name').append(option);
        }
        if (brands.length) $('type-brand-name').value = brands[0].brand.name;
        const layers = current.canonical_timeline?.composition?.layers || [];
        for (const row of packet.layers) {
          const label = document.createElement('label'), input = document.createElement('input'); input.type = 'checkbox';
          input.disabled = row.locked || !row.enabled;
          label.append(input, document.createTextNode(` ${row.text} · ${row.id} · ${row.status.style}` +
            (row.status.library === 'changed' ? ' · saved brand changed; existing appearance retained' : '') +
            (row.locked ? ' · locked' : '')));
          $('type-brand-targets').append(label, document.createElement('br'));
          const layer = layers.find(layer => layer.layer_id === row.id);
          input.onchange = () => {
            invalidate();
            if (input.checked && layer) $('type-brand-time').value = ((layer.timeline_start_us + layer.timeline_end_us) / 2e6).toFixed(6);
          };
          targets.push({id: row.id, input});
        }
        $('type-brand-note').textContent = brands.length ?
          'Select existing Type explicitly. Custom paragraph fonts/colors and graphic colors stay until you choose their options. Copy, layout and motion stay.' :
          'Save a named brand in Caption review first, then refresh. The same saved brand is used here.';
        $('type-brand-plan').disabled = !brands.length;
      } catch(error) {if (generation === bindSerial) status(error.message);}
    }
    for (const id of ['type-brand-name','type-brand-font-role','type-brand-ink','type-brand-paragraphs','type-brand-supports','type-brand-time']) $(id).addEventListener('input', invalidate);
    $('type-brand-plan').onclick = run(async () => {
      invalidate(); const generation = serial, body = read();
      const result = await request('/api/typography/brand-plan', body);
      if (generation !== serial || state()?.revision !== body.expected_revision) return;
      pending = {body, result, previewed: false};
      $('type-brand-summary').textContent = result.changes.map(row => `${row.id}: ${row.old_font} → ${row.new_font}; RGB ${row.old_color.join(',')} → ${row.new_color.join(',')}` +
        (row.script_font_required ? '\nBundled Devanagari coverage is required for this text.' : '') +
        (row.paragraph_customizations_retained ? '\nCustom paragraph styling retained.' : '') +
        (row.support_customizations_retained ? '\nCustom graphic colors retained.' : '')).join('\n\n') +
        '\n\n' + result.limits.join('\n') + '\n\nFinal text findings: ' + result.text_review.issues.length +
        result.text_review.issues.map(issue => `\n${issue.severity}: ${issue.target_id}: ${issue.message}`).join('');
      $('type-brand-proposal').hidden = false;
      status('Brand proposal ready. Preview the native draft and review it before applying.');
    });
    $('type-brand-preview').onclick = run(async () => {
      if (!pending) throw Error('Prepare a current brand proposal first.');
      const generation = serial, selected = pending;
      selected.previewed = false; $('type-brand-confirm').checked = false; $('type-brand-apply').disabled = true;
      $('type-brand-frame').hidden = true;
      const response = await fetch('/api/typography/brand-preview', {method: 'POST',
        headers: {'Content-Type':'application/json'}, body: JSON.stringify(selected.body)});
      if (!response.ok) {const error = await response.json();throw Error(error.error?.message || error.error || 'Native preview failed.');}
      if (response.headers.get('X-Neptune-Type-Brand') !== selected.body.expected_brand_sha256) throw Error('Native brand preview identity changed.');
      const blob = await response.blob();
      if (generation !== serial || pending !== selected || state()?.revision !== selected.body.expected_revision) return;
      if (image) URL.revokeObjectURL(image); image = URL.createObjectURL(blob);
      $('type-brand-frame').src = image; $('type-brand-frame').hidden = false;
      selected.previewed = true; $('type-brand-confirm').checked = false;
      status('Native draft ready at the chosen output time. One frame does not qualify the complete moving edit.');
    });
    $('type-brand-confirm').onchange = () => {$('type-brand-apply').disabled = !(pending?.previewed && $('type-brand-confirm').checked);};
    $('type-brand-apply').onclick = run(async () => {
      const selected = pending;
      if (!selected?.previewed || !$('type-brand-confirm').checked) throw Error('Preview and review this current native draft first.');
      if (state()?.revision !== selected.body.expected_revision) throw Error('Refresh and review the changed project.');
      $('type-brand-apply').disabled = true;
      await request('/api/edit-plan/apply', {plan: selected.result.plan});
      invalidate(); await onApplied(); status('Reviewed shared brand saved for selected Type.');
    });
    $('type-brand-discard').onclick = invalidate;
    return {bind, invalidate};
  }};
})();
